"""Local comparison engine tests. No process or socket is started."""
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch


class RunnerTests(TestCase):
    def setUp(self):
        from ml.llm import situation_runner
        self.runner = situation_runner

    def test_no_home_or_unknown_route(self):
        engine = self.runner.Engine(Path("weights"), Path("adapter"), "base", "candidate")
        with self.assertRaises(ValueError):
            engine("home", {"model": "base"}, None)

    def test_no_alias_for_base(self):
        engine = self.runner.Engine(Path("weights"), Path("adapter"), "base", "candidate")
        with self.assertRaises(ValueError):
            engine("S01", {"model": "candidate"}, None)

    def test_explicit_lora_only(self):
        engine = self.runner.Engine(Path("weights"), Path("adapter"), "base", "candidate")
        with patch.object(self.runner, "_exchange") as post:
            post.return_value = dict(model="candidate", id="one", object="chat.completion",
                                     choices=[dict(index=0, finish_reason="stop",
                                                   message=dict(role="assistant", content="{}"))])
            self.assertEqual(engine("S01", {"model": "candidate"}, Path("adapter")), "{}")
            with self.assertRaises(ValueError):
                engine("S02", {"model": "candidate"}, Path("adapter"))
            with self.assertRaises(ValueError):
                engine("S01", {"model": "candidate"}, Path("other"))

    def test_local_paths_are_not_executed_as_shell(self):
        engine = self.runner.Engine(Path("weights"), Path("adapter"), "base", "candidate")
        args = engine.command()
        self.assertIn("candidate=adapter", args)
        self.assertIn("fp8_per_tensor", args)
        self.assertEqual(args[args.index("--host") + 1], "127.0.0.1")
        self.assertNotIn("--trust-remote-code", args)
