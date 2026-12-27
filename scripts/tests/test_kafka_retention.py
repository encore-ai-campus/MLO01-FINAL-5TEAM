"""Check the production retention policy without contacting a broker."""

import re
import unittest
from pathlib import Path

import yaml

PLAYBOOK = Path(__file__).resolve().parents[2] / "infra/srcs/ansible/playbooks/kafka-clean-retention.yml"


def policy():
    return yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8"))[0]["vars"]


class KafkaRetentionTest(unittest.TestCase):

    def test_only_clean_topic_is_targeted(self):
        command = policy()["kafka_config_cli"]
        self.assertEqual(command[command.index("--entity-type") + 1], "topics")
        self.assertEqual(command[command.index("--entity-name") + 1], "rec_behavior_clean")

    def test_retention_is_thirty_days_in_milliseconds(self):
        self.assertEqual(policy()["retention_ms"], 30 * 24 * 60 * 60 * 1000)

    def test_broker_output_excludes_other_retention_limits(self):
        output = (
            "  delete.retention.ms=86400000 sensitive=false\n"
            "  local.retention.ms=-2 sensitive=false\n"
            "  retention.ms=604800000 sensitive=false synonyms={}\n"
        )
        self.assertEqual(re.findall(policy()["retention_pattern"], output), ["604800000"])
