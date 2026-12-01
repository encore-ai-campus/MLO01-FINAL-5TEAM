"""Synthetic CF export provenance; no PostgreSQL, SQLite or registration required."""

from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ml.rec_model.relation_provenance import FROZEN_RELATION_FORMAT, read_generation_report, relation_times
from ml.retraining.recommendation_relations import checked_export, export_relations
from ml.retraining.recommendation_stages import file_sha, write_json


class RelationIdentityTests(unittest.TestCase):
    def setUp(self):
        from reco.core import Event
        from reco.team_replay import load_policy
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.cutoff = 1573776000
        self.policy = {**load_policy(), "cf_min_users": 1}
        self.rows = []
        for user in (1, 2):
            for item in (10, 20):
                event = Event(f"{user}-{item}", self.cutoff - 100 + item, len(self.rows), "synthetic",
                              user, item, 1, None, None, float(item), f"raw-{user}", f"session-{user}")
                self.rows.append((event, event.session))
        self.rows.sort(key=lambda row: row[0].ts)

    def export(self, name="export", *, rows=None, policy=None, cutoff=None, input_sha="a" * 64):
        return export_relations(self.rows if rows is None else rows, self.policy if policy is None else policy,
                                self.cutoff if cutoff is None else cutoff, self.root / name, input_sha)

    def metadata(self, bundle):
        import json
        return json.loads((bundle / "manifest.json").read_bytes()), read_generation_report(bundle)

    def test_same_frozen_input_is_deterministic_and_retries_without_fit(self):
        first, second = self.export("one"), self.export("two")
        self.assertEqual(first.name, second.name)
        for name in ("neighbors.json", "item_neighbors.csv", "manifest.json", "export_report.json"):
            self.assertEqual((first / name).read_bytes(), (second / name).read_bytes())
        with patch("reco.cf.fit", side_effect=AssertionError("unexpected refit")):
            self.assertEqual(self.export("one"), first)
        manifest, report = self.metadata(first)
        self.assertEqual(manifest["relation_export_format"], FROZEN_RELATION_FORMAT)
        self.assertNotIn("event_db_sha256", manifest)
        self.assertNotIn("event_db_sha256", report)
        self.assertEqual(report["policy"], self.policy)
        self.assertEqual(relation_times(manifest, report)[0].timestamp(), self.cutoff)

    def test_duplicate_session_action_changes_version_when_scores_do_not_change(self):
        repeated = replace(self.rows[0][0], event_id="repeat", ts=self.cutoff - 1)
        first = self.export("one")
        second = self.export("two", rows=[*self.rows, (repeated, repeated.session)])
        a, ga = self.metadata(first)
        b, gb = self.metadata(second)
        self.assertEqual(a["checksums"]["neighbors.json"], b["checksums"]["neighbors.json"])
        self.assertNotEqual(ga["support"]["newest_event_ts"], gb["support"]["newest_event_ts"])
        self.assertNotEqual(a["retriever_version"], b["retriever_version"])
        self.assertNotEqual(a["checksums"]["item_neighbors.csv"], b["checksums"]["item_neighbors.csv"])
        # The 49 importer keys ready identities by this version, so these inputs no longer collide.
        identities = {m["retriever_version"]: (m["checksums"]["item_neighbors.csv"], g["support"]["relations"],
                       relation_times(m, g)[1]) for m, g in ((a, ga), (b, gb))}
        self.assertEqual(len(identities), 2)

    def test_frozen_manifest_policy_and_cutoff_are_version_inputs(self):
        baseline, _ = self.metadata(self.export("baseline"))
        variants = (
            {"input_sha": "b" * 64},
            {"policy": {**self.policy, "cf_block_items": self.policy["cf_block_items"] + 1}},
            {"cutoff": self.cutoff + 1},
        )
        for index, options in enumerate(variants):
            with self.subTest(options=options):
                changed, _ = self.metadata(self.export(f"variant-{index}", **options))
                self.assertEqual(changed["checksums"]["neighbors.json"], baseline["checksums"]["neighbors.json"])
                self.assertNotEqual(changed["retriever_version"], baseline["retriever_version"])

    def test_changed_policy_cannot_reuse_an_existing_marker(self):
        self.export()
        with self.assertRaisesRegex(ValueError, "another policy"):
            self.export(policy={**self.policy, "cf_block_items": self.policy["cf_block_items"] + 1})

    def test_generation_identity_cannot_be_rebound_without_a_new_version(self):
        manifest, report = self.metadata(self.export())
        for field in ("support", "policy", "relation_identity", "relation_csv_sha256", "retriever_version"):
            changed = deepcopy(report)
            if field == "support":
                changed[field]["newest_event_ts"] -= 1
            elif field == "policy":
                changed[field]["cf_block_items"] += 1
            elif field == "relation_identity":
                changed[field]["input_manifest_sha256"] = "b" * 64
            else:
                changed[field] = "changed"
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "does not match"):
                relation_times(manifest, changed)

    def test_unknown_or_one_sided_format_is_rejected(self):
        manifest, report = self.metadata(self.export())
        for changed in ({**report, "relation_export_format": "unknown"},
                        {key: value for key, value in report.items() if key != "relation_export_format"}):
            with self.assertRaisesRegex(ValueError, "format"):
                relation_times(manifest, changed)

    def test_new_format_does_not_masquerade_as_a_sqlite_export(self):
        manifest, report = self.metadata(self.export())
        with self.assertRaisesRegex(ValueError, "does not match"):
            relation_times({**manifest, "event_db_sha256": "e" * 64}, {**report, "event_db_sha256": "e" * 64})

    def test_interrupted_marker_publication_recovers_identical_bundle(self):
        bundle = self.export()
        (bundle.parent / "result.json").unlink()
        self.assertEqual(self.export(), bundle)
        self.assertEqual(checked_export(bundle.parent, "a" * 64, self.cutoff)[0], bundle)

    def test_interrupted_bundle_and_completed_bundle_tampering_are_rejected(self):
        for interrupted in (False, True):
            with self.subTest(interrupted=interrupted):
                bundle = self.export(str(interrupted))
                if interrupted:
                    (bundle.parent / "result.json").unlink()
                (bundle / "neighbors.json").write_bytes(b"{}")
                with self.assertRaisesRegex(ValueError, "checksum|Interrupted"):
                    self.export(str(interrupted))

    def test_updated_file_checksum_still_cannot_hide_a_report_identity_change(self):
        import json
        bundle = self.export()
        manifest, report = self.metadata(bundle)
        report["support"]["newest_event_ts"] -= 1
        write_json(bundle / "export_report.json", report)
        marker = bundle.parent / "result.json"
        record = json.loads(marker.read_bytes())
        record["checksums"]["export_report.json"] = file_sha(bundle / "export_report.json")
        write_json(marker, record)
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.export()

    def test_existing_team_native_and_sqlite_export_formats_remain_accepted(self):
        cutoff, source, snapshot = self.cutoff, "a" * 64, "b" * 20
        name = f"{cutoff}-{snapshot}-{source[:12]}-team"
        version = "cf-" + snapshot
        manifest = {"data_version": source, "sample": "team", "bundle_version": "replay-" + name,
                    "retriever_version": version, "retriever_snapshots": [{"version": version, "cutoff_ts": cutoff}],
                    "checksums": {"neighbors.json": "b" * 64, "item_neighbors.csv": "c" * 64}}
        report = {"manifest_sha256": source, "bundle": name, "sample": "team", "cutoff": "2019-11-15T00:00:00Z",
                  "support": {"cutoff_ts": cutoff, "newest_event_ts": cutoff - 1, "relations": 2}}
        self.assertEqual(relation_times(manifest, report)[1].timestamp(), cutoff - 1)
        common = {"event_db_sha256": "d" * 64, "relation_rows": 2, "retriever_version": version,
                  "bundle_version": "existing-sqlite-export"}
        manifest.update(common)
        report.update(common, relation_csv_sha256="c" * 64)
        self.assertEqual(relation_times(manifest, report)[1].timestamp(), cutoff - 1)
        with self.assertRaisesRegex(ValueError, "does not match"):
            relation_times(manifest, {**report, "event_db_sha256": "e" * 64})


if __name__ == "__main__":
    unittest.main()
