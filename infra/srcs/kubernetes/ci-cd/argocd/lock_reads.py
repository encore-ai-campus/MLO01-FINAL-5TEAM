# Embedded in the existing, reviewed SSH dispatcher by prepare_lock_reads.py.
# Keep this class self-contained. It does not parse SSH strings or run commands.
class LockInventory:
    """Restricted read-only projections consumed by the Jenkins release lock."""

    POLICY = 'ValidatingAdmissionPolicy'
    BINDING = POLICY + 'Binding'
    API = 'admissionregistration.k8s.io/v1'
    NAMES = ('team5-release-lock', 'team5-release-lock-redis')
    POD_LABELS = ('app', 'sparkoperator.k8s.io/app-name', 'job-name', 'controller-uid',
                  'batch.kubernetes.io/job-name', 'batch.kubernetes.io/controller-uid')

    def __init__(self, get):
        self.get = get

    @staticmethod
    def require(ok):
        if not ok:
            raise ValueError('unsupported lock inventory')

    @staticmethod
    def keep(row, *keys):
        return {k: row[k] for k in keys if k in row}

    @classmethod
    def metadata(cls, row, labels):
        meta = row['metadata']
        cls.require(meta.get('namespace') == 'default' and meta.get('name') and meta.get('uid'))
        safe = cls.keep(meta, 'name', 'namespace', 'uid', 'generateName', 'generation',
                        'resourceVersion', 'deletionTimestamp')
        safe['labels'] = cls.keep(meta.get('labels', {}), *labels)
        safe['ownerReferences'] = [cls.keep(ref, 'kind', 'uid', 'name')
                                   for ref in meta.get('ownerReferences', [])]
        return safe

    @classmethod
    def pod(cls, row):
        cls.require(row.get('kind') == 'Pod')
        return dict(kind='Pod', metadata=cls.metadata(row, cls.POD_LABELS),
                    status=cls.keep(row.get('status', {}), 'phase'))

    @classmethod
    def job(cls, row):
        cls.require(row.get('kind') == 'Job')
        original = row['spec']['template']
        labels = cls.keep(original.get('metadata', {}).get('labels', {}), 'app')
        # Preserve the original replay classification, never the command or arguments.
        containers = original['spec']['containers']
        cls.require(isinstance(containers, list) and containers)
        replay = any('replay' in arg for c in containers for arg in c.get('command', []) + c.get('args', []))
        template = dict(metadata=dict(labels=labels), spec=dict(containers=[dict(args=['replay'] if replay else [])]))
        spec = cls.keep(row['spec'], 'suspend')
        spec['template'] = template
        source = row.get('status', {})
        status = cls.keep(source, 'active', 'ready', 'terminating')
        status['conditions'] = [cls.keep(c, 'type', 'status') for c in source.get('conditions', [])]
        return dict(kind='Job', metadata=cls.metadata(row, ('app',)), spec=spec, status=status)

    @classmethod
    def policy(cls, row):
        cls.require(row['apiVersion'] == cls.API and row['kind'] in (cls.POLICY, cls.BINDING))
        meta = cls.keep(row['metadata'], 'name', 'uid', 'generation', 'deletionTimestamp')
        cls.require(meta['name'] in cls.NAMES and not row['metadata'].get('namespace'))
        # The client compares the complete spec. Dropping selectors could hide policy drift.
        result = dict(kind=row['kind'], apiVersion=cls.API, metadata=meta, spec=row['spec'])
        if row['kind'] == cls.POLICY:
            status = row.get('status', {})
            result['status'] = cls.keep(status, 'observedGeneration')
            checked = status.get('typeChecking')
            if isinstance(checked, dict):
                flags = [{}] if checked.get('expressionWarnings') else []
                result['status']['typeChecking'] = dict(expressionWarnings=flags)
        return result

    @classmethod
    def allowed(cls, query):
        # Exactly the three ordered pair combinations sent by job_guard.blocking.
        pairs = [tuple(kind.lower() + '/' + name for kind in (cls.POLICY, cls.BINDING))
                 for name in cls.NAMES]
        for resources in (('jobs',), ('pods',), *pairs, pairs[0] + pairs[1]):
            if query == ['get', *resources, '-o', 'json']:
                return resources
        raise ValueError('unsupported lock read')

    @classmethod
    def policies(cls, rows, resources):
        objects = [cls.policy(row) for row in rows]
        actual = {obj['kind'].lower() + '/' + obj['metadata']['name'] for obj in objects}
        cls.require(len(objects) == len(resources) and actual == set(resources))
        return objects

    def read(self, query):
        resources = self.allowed(query)
        # Only server-owned literals reach the existing kubectl get helper.
        data = self.get(*resources)
        kind = {'jobs': 'JobList', 'pods': 'PodList'}.get(resources[0], 'List')
        meta = data.get('metadata')
        rows = data.get('items')
        self.require(data.get('kind') in ('List', kind) and isinstance(rows, list))
        self.require(isinstance(meta, dict) and not meta.get('continue') and not meta.get('remainingItemCount'))
        if resources == ('jobs',):
            items = [self.job(row) for row in rows]
        elif resources == ('pods',):
            items = [self.pod(row) for row in rows]
        else:
            items = self.policies(rows, resources)
        return dict(kind=data['kind'], metadata=self.keep(meta, 'resourceVersion'), items=items)
