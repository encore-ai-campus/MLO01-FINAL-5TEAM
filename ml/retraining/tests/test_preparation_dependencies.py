"""Build the ML task groups with a dependency-recording Airflow SDK stand-in."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from ml.retraining.airflow_tasks import add_model_tasks


class Operator:
    def __init__(self, dag, task_id):
        self.dag, self.task_id, self.parents = dag, task_id, set()

    def set_upstream(self, other):
        self.parents.add(other.task_id)


class PreparationDependenciesTests(TestCase):
    def graph(self, models):
        dag = SimpleNamespace(task_dict={})

        def group(group_id):
            dag.group = group_id
            return lambda function: function

        def task(function=None, **options):
            def decorate(callback):
                def wire(*inputs):
                    name = dag.group + "." + callback.__name__
                    operator = dag.task_dict[name] = Operator(dag, name)
                    for item in inputs:
                        if hasattr(item, "operator"):
                            operator.set_upstream(item.operator)
                    return SimpleNamespace(operator=operator)
                return wire
            return decorate if function is None else decorate(function)

        sdk = SimpleNamespace(task=task, task_group=group, get_current_context=None)
        with patch.dict("sys.modules", {"airflow.sdk": sdk}):
            for model in models:
                add_model_tasks(model, None, None, None, None)
        return dag.task_dict

    def test_either_failed_preparation_blocks_both_training_paths(self):
        names = ("rec_model", "conversion_model")
        for order in (names, names[::-1]):
            tasks = self.graph(order)
            for failed in names:
                blocked = {failed + ".prepare"}
                while True:
                    downstream = {key for key, op in tasks.items() if op.parents & blocked}
                    if downstream <= blocked:
                        break
                    blocked.update(downstream)
                self.assertLessEqual({"rec_model.relations", "rec_model.train", "conversion_model.train",
                                      "rec_model.register", "conversion_model.register"}, blocked)
            self.assertFalse(tasks["rec_model.prepare"].parents & {"conversion_model.prepare"})

    def test_single_model_graph_has_no_missing_sibling(self):
        for model in ("rec_model", "conversion_model"):
            tasks = self.graph([model])
            self.assertTrue(all(parent in tasks for op in tasks.values() for parent in op.parents))
