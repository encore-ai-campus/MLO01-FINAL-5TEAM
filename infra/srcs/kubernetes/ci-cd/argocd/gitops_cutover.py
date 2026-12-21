"""Offline cutover planner. Never run kubectl, connect to Argo CD or handle tokens."""
import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import sys

import yaml

import release


def repository():
    """Render only a generator. The operator supplies read-token outside both repositories."""
    return {
        'apiVersion': 'kustomize.config.k8s.io/v1beta1', 'kind': 'Kustomization',
        'namespace': 'argocd',
        'generatorOptions': {'disableNameSuffixHash': True,
                             'labels': {'argocd.argoproj.io/secret-type': 'repository'}},
        'secretGenerator': [{
            'name': 'team5-gitops-read',
            'literals': ['type=git', 'project=default', 'url=' + release.GITOPS_URL,
                         'username=x-access-token'],
            'files': ['password=read-token'],
        }],
    }


def registrations():
    release.gitops_preview({'applications': {}})
    return {app['metadata']['name']: app for app in
            yaml.safe_load_all((release.HERE / 'gitops-main.yaml').read_bytes())}


def inventory(snapshot):
    if snapshot.get('kind') not in ('List', 'ApplicationList') or snapshot['metadata'].get('continue'):
        raise ValueError('Expected the complete Application list in argocd')
    apps = {}
    for app in snapshot['items']:
        meta = app['metadata']
        if (app['kind'] != 'Application' or app['apiVersion'] != 'argoproj.io/v1alpha1'
                or meta['namespace'] != 'argocd' or meta['name'] in apps):
            raise ValueError('Invalid or duplicate Application')
        apps[meta['name']] = app
    return apps


def blockers(current, target):
    if current is None:
        return []
    meta, spec, status = current['metadata'], current['spec'], current.get('status', {})
    source, policy = spec.get('source', {}), spec.get('syncPolicy', {})
    expected = target['spec']
    reasons = []
    if (meta.get('ownerReferences') or meta.get('deletionTimestamp') or not meta.get('uid')
            or not meta.get('resourceVersion') or current.get('operation')
            or status.get('operationState', {}).get('phase') in ('Running', 'Terminating')):
        reasons.append('managed-or-busy')
    if (spec.get('project') != expected['project'] or spec.get('destination') != expected['destination']
            or spec.get('sources')):
        reasons.append('ownership')
    if 'automated' in policy and spec != expected:
        reasons.append('automation')
    if (spec.get('ignoreDifferences') or policy.get('syncOptions', []) not in ([], ['FailOnSharedResource=true'])
            or set(policy) - {'automated', 'syncOptions'}):
        reasons.append('custom-policy')
    if source != expected['source']:
        legacy = yaml.safe_load(release.application_file(meta['name']).read_bytes())['spec']['source']
        if source != legacy:
            reasons.append('overrides-or-unknown-source')
    if (status.get('sync', {}).get('status') != 'Synced' or status.get('health', {}).get('status') != 'Healthy'
            or status.get('conditions')):
        reasons.append('not-clean')
    return reasons


def conflicts(name, apps, target):
    reasons = blockers(apps.get(name), target)
    if name == 'spark-nov-full' and {'spark', 'spark-decision'} & apps.keys():
        reasons.append('spark-ownership')
    return reasons


def transition(action, current, target, patch, revision, reviewed):
    """Move only a reviewed legacy spec to a pinned, manual comparison."""
    name = target['metadata']['name']
    if name not in ('frontend', 'backend', 'feedback-bronze-1216', 'airflow'):
        raise ValueError('Unexpected migration target')
    legacy = yaml.safe_load(release.application_file(name).read_bytes())['spec']['source']
    spec, status = current['spec'], current['status']
    source = dict(spec['source'])
    overrides = source.pop('kustomize', {})
    policy = spec.get('syncPolicy', {})
    allowed = {'frontend': {'images'}, 'backend': {'images', 'patches'},
               'feedback-bronze-1216': {'patches'}, 'airflow': {'patches'}}
    if (source != legacy or not overrides or set(overrides) != allowed[name]
            or set(spec) - {'project', 'source', 'destination', 'syncPolicy', 'ignoreDifferences'}
            or set(blockers(current, target)) & {'ownership', 'managed-or-busy'}
            or status.get('health', {}).get('status') != 'Healthy' or status.get('conditions')
            or status.get('sync', {}).get('status') not in ('Synced', 'OutOfSync')):
        raise ValueError('Unrecognized or unsafe legacy Application')
    if action == 'pause':
        if name != 'backend' or set(policy) != {'automated'} or spec.get('ignoreDifferences'):
            raise ValueError('Only the legacy backend may pause automation')
        return patch + [{'op': 'remove', 'path': '/spec/syncPolicy/automated'}]
    if policy and not (name == 'airflow' and policy == {'syncOptions': ['RespectIgnoreDifferences=true']}):
        raise ValueError('Pause automation and review custom sync options first')
    ignored = spec.get('ignoreDifferences', [])
    if ignored and (name != 'airflow' or any(
            r.get('kind') != 'ConfigMap' or r.get('name') not in ('airflow-config', 'airflow-training')
            or r.get('namespace') != 'default' for r in ignored)):
        raise ValueError('Unknown ignore rules')
    if not re.fullmatch('[0-9a-f]{40}', revision or ''):
        raise ValueError('Full GitOps revision required')
    # Bind the reviewed dev baseline, overrides, resource differences and destination.
    evidence = [current['metadata']['uid'], spec, status['sync'], status.get('resources', []), target, revision]
    digest = hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()
    if action == 'review':
        return dict(app=name, revision=revision, review_sha256=digest,
                    overrides=sorted(overrides), ignored_maps=[r['name'] for r in ignored])
    if action != 'reconcile' or reviewed != digest:
        raise ValueError('Review the exact legacy settings and GitOps revision first')
    manual = deepcopy(target['spec'])
    manual['source']['targetRevision'] = revision
    del manual['syncPolicy']['automated']
    return patch + [{'op': 'replace', 'path': '/spec', 'value': manual}]


def operation(action, target, apps, repo, revision=None, reviewed=None):
    """Return a create-only Application or a resourceVersion-guarded JSON patch."""
    if (repo.get('repo') != release.GITOPS_URL or repo.get('type') != 'git'
            or repo.get('project') != 'default' or repo.get('insecure')
            or repo.get('connectionState', {}).get('status') != 'Successful'):
        raise ValueError('Verify the private GitOps repository connection in project default')
    name = target['metadata']['name']
    release.gitops_source(target, name)
    current = apps.get(name)
    manual = deepcopy(target)
    del manual['spec']['syncPolicy']['automated']
    reasons = conflicts(name, apps, target)
    if action == 'stage' and current is None and not reasons:
        return manual
    if not current:
        raise ValueError(', '.join(reasons) or 'Stage the Application first')
    patch = [{'op': 'test', 'path': '/metadata/' + key, 'value': current['metadata'][key]}
             for key in ('uid', 'resourceVersion')]
    if action in ('pause', 'review', 'reconcile'):
        return transition(action, current, target, patch, revision, reviewed)
    if action == 'stage' and revision and re.fullmatch('[a-f0-9]{40}', revision):
        pinned = deepcopy(manual['spec'])
        pinned['source']['targetRevision'] = revision
        sync = current['status']['sync']
        if (current['spec'] == pinned and not conflicts(name, apps, dict(target, spec=pinned))
                and sync.get('revision') == revision and sync.get('comparedTo', {}).get('source') == pinned['source']):
            return patch + [{'op': 'replace', 'path': '/spec/source/targetRevision', 'value': 'main'}]
    if reasons:
        raise ValueError(name + ': ' + ', '.join(reasons))
    if action == 'stage':
        if current['spec']['source'] == manual['spec']['source']:
            raise ValueError('Already using GitOps main')
        return patch + [{'op': 'add', 'path': '/spec/' + key, 'value': manual['spec'][key]}
                        for key in ('source', 'syncPolicy')]
    sync = current['status']['sync']
    if (action != 'enable' or not re.fullmatch('[a-f0-9]{40}', revision or '')
            or sync.get('revision') != revision or current['spec'] != manual['spec']
            or sync.get('comparedTo', {}).get('source') != manual['spec']['source']):
        raise ValueError('Manual GitOps comparison must match the reviewed main commit')
    return patch + [{'op': 'add', 'path': '/spec/syncPolicy/automated',
                     'value': target['spec']['syncPolicy']['automated']}]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('repository', 'audit', 'pause', 'review', 'reconcile', 'stage', 'enable'))
    parser.add_argument('--app')
    parser.add_argument('--repo', type=Path, help='Argo CD repository status JSON, no credentials')
    parser.add_argument('--revision', help='Reviewed full GitOps main SHA')
    parser.add_argument('--reviewed', help='Fingerprint of independently reviewed settings')
    args = parser.parse_args()
    if args.action == 'repository':
        print(yaml.safe_dump(repository(), sort_keys=False), end='')
        return
    targets = registrations()
    apps = inventory(json.load(sys.stdin))
    if args.action == 'audit':
        for name, target in targets.items():
            state = 'missing' if name not in apps else 'manual-review'
            if name in apps and apps[name]['spec'] == target['spec']:
                state = 'gitops-configured'
            print(name, ','.join(conflicts(name, apps, target)) or state)
        return
    if args.app not in targets or not args.repo:
        parser.error('Specify one registered --app and its --repo status file')
    result = operation(args.action, targets[args.app], apps, json.loads(args.repo.read_bytes()),
                       args.revision, args.reviewed)
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    try:
        main()
    except (OSError, KeyError, TypeError, AttributeError, json.JSONDecodeError, yaml.YAMLError):
        sys.exit('Invalid cutover input')
    except ValueError as error:
        sys.exit(str(error))
