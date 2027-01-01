"""Offline readiness report. Never read Jenkins secrets or change flags."""
import argparse
import json
from pathlib import Path
import re
import sys

import yaml
import ci

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'argocd'))
import discord_approval
import release

FLAGS = {
    'ci': ('CI_PUBLISH_ENABLED', 'CD_TRIGGER_ENABLED', 'CD_GITOPS_ENABLED'),
    'cd': ('CD_GITOPS_ENABLED', 'CD_APPLY_ENABLED', 'CD_DISCORD_APPROVAL_ENABLED', 'CD_RECHECK_ENABLED'),
    'config': ('CD_GITOPS_ENABLED', 'CD_APPLY_ENABLED', 'CD_DISCORD_APPROVAL_ENABLED', 'CD_CONFIG_APPLY_ENABLED'),
}
READ = 'team5-gitops-main-read-https'
DEPLOY = {READ, 'team5-gitops-main-write', 'team5-cd-discord-bot', 'argocd-deploy-ssh', 'argocd-deploy-known-hosts'}
CREDENTIALS = {'ci': {READ, 'dockerhub-pull', 'dockerhub-push'}, 'cd': DEPLOY, 'config': DEPLOY}


def controls(root):
    review = ci.control_review(root)
    apps = set()
    for app in yaml.safe_load_all((root / ci.CONTROL_FILES[0]).read_bytes()):
        name = app['metadata']['name']
        if (name in apps or app.get('kind') != 'Application'
                or app.get('apiVersion') != 'argoproj.io/v1alpha1'):
            raise ValueError('Unexpected or duplicate application')
        release.gitops_source(app, name, registration=True)
        apps.add(name)
    if apps != ci.REGISTERED_APPLICATIONS:
        raise ValueError('Incomplete GitOps registration')
    policy, binding = yaml.safe_load_all((root / ci.CONTROL_FILES[-1]).read_bytes())
    spec = policy['spec']
    rules = [{'apiGroups': ['argoproj.io'], 'apiVersions': ['v1alpha1'],
              'operations': ['UPDATE'], 'resources': ['applications']}]
    match, = spec['matchConditions']
    source, = [row['expression'].strip() for row in spec['validations']]
    scope = match['expression'].strip()
    names = re.search(r"request.name in \[([^\]]+)\]", scope)
    if not names or set(re.findall("'([a-z0-9-]+)'", names[1])) != apps:
        raise ValueError('Unexpected GitOps source guard scope')
    if (policy['kind'] != 'ValidatingAdmissionPolicy' or binding['kind'] != 'ValidatingAdmissionPolicyBinding'
            or binding['spec'] != {'policyName': policy['metadata']['name'], 'validationActions': ['Deny']}
            or spec['failurePolicy'] != 'Fail' or spec['matchConstraints'] != {'resourceRules': rules}
            or not scope.startswith("request.namespace == 'argocd' &&")
            or not scope.endswith("oldObject.spec.source.repoURL == '" + release.GITOPS_URL + "'")
            or not all('object.spec.source.' + key + ' == oldObject.spec.source.' + key in source
                       for key in ('path', 'repoURL', 'targetRevision'))
            or "targetRevision == 'main'" not in source or '!has(object.spec.sources)' not in source):
        raise ValueError('Unexpected GitOps source guard')
    return review['sha256']


def missing_credentials(job, env):
    required = CREDENTIALS[job].copy()
    if job != 'config' and env.get(job.upper() + '_DISCORD_ENABLED') == 'true':
        required.add('team5-' + job + '-discord-webhook')
    ids = env.get('credentials', [])
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise ValueError('Expected credential IDs only')
    return [job + '.' + key for key in sorted(required.difference(ids))]


def check_approval_settings(job, env, identities, digest, problems):
    try:
        channel, = discord_approval.ids(env.get('CD_DISCORD_CHANNEL_ID', ''))
        guild, = discord_approval.ids(env.get('CD_DISCORD_GUILD_ID', ''))
        approvers = frozenset(discord_approval.approver_ids(env))
        identities.add((guild, channel, approvers))
        if len(approvers) != 2 or len(identities) != 1 or env.get('approvers_verified') is not True:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        problems.append(job + '.discord_identity')
    if env.get('CD_ARGOCD_REVIEWED_SHA256') != digest:
        problems.append(job + '.CD_ARGOCD_REVIEWED_SHA256')


def check_image_scope(data, problems):
    scopes = []
    for job in ('ci', 'cd'):
        env = data.get(job, {})
        try:
            apps = release.deployment_policy.configured_apps(env.get('CD_GITOPS_IMAGE_APPS'))
        except ValueError:
            problems.append(job + '.CD_GITOPS_IMAGE_APPS')
            continue
        pin = env.get('CD_BACKEND_ONLY_REVISION')
        if pin is not None and ('backend' not in apps or not re.fullmatch('[a-f0-9]{40}', str(pin))):
            problems.append(job + '.CD_BACKEND_ONLY_REVISION')
        scopes.append((apps, pin, env.get('CD_STREAM_ENABLED') == 'true'))
    if len(scopes) == 2 and scopes[0] != scopes[1]:
        problems.append('ci.cd.image_scope')


def missing(data, digest, config=False):
    problems = []
    identities = set()
    for job in ('ci', 'cd', 'config') if config else ('ci', 'cd'):
        env = data.get(job, {})
        if not isinstance(env, dict):
            raise ValueError('Invalid job evidence')
        problems.extend(job + '.' + flag for flag in FLAGS[job] if env.get(flag) != 'true')
        if job == 'cd' and env.get('CD_SPARK_PROFILE') != 'spark-nov-full':
            problems.append('cd.CD_SPARK_PROFILE')
        problems.extend(missing_credentials(job, env))
        if job != 'ci':
            check_approval_settings(job, env, identities, digest, problems)
    check_image_scope(data, problems)
    for check in ('ci_pvc', 'cd_pvc', 'argo_sources', 'source_guard', 'restricted_ssh', 'recovery_rbac'):
        if data.get(check) is not True:
            problems.append(check)
    return problems


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--evidence', type=Path)
    parser.add_argument('--config', action='store_true')
    args = parser.parse_args()
    digest = controls(ci.ROOT)
    print('Control SHA-256:', digest)
    if not args.evidence:
        print('Local files only. Jenkins and cluster readiness unknown.')
        sys.exit(2)
    issues = missing(json.loads(args.evidence.read_bytes()), digest, args.config)
    print('Missing or inconsistent:', ', '.join(issues) or 'none in supplied evidence')
    sys.exit(int(bool(issues)))
