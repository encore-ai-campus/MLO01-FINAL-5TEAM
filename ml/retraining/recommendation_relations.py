"""Export existing CF results in the 49 loader format, without a serving SQLite DB."""

import csv
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from ml.retraining.recommendation_stages import file_sha, write_json


def checked_export(output, input_sha, cutoff=None, *, policy=None):
    from ml.rec_model.relation_provenance import identity_sha256, relation_times
    output = Path(output)
    record = json.loads((output / "result.json").read_bytes())
    if (record["input_manifest_sha256"] != input_sha or (cutoff is not None and record["cutoff"] != cutoff)
            or Path(record["bundle"]).name != record["bundle"]):
        raise ValueError("Existing relation export belongs to another frozen input")
    bundle = output / record["bundle"]
    for name, checksum in record["checksums"].items():
        if file_sha(bundle / name) != checksum:
            raise ValueError("Existing relation export checksum differs")
    manifest = json.loads((bundle / "manifest.json").read_bytes())
    report = json.loads((bundle / "export_report.json").read_bytes())
    boundary, _ = relation_times(manifest, report)
    if (manifest["retriever_version"] != record["retriever_version"] or manifest["data_version"] != input_sha
            or int(boundary.timestamp()) != record["cutoff"]):
        raise ValueError("Existing relation identity differs")
    if (record.get("relation_export_format") != manifest.get("relation_export_format")
            or (policy is not None and "relation_identity" in manifest
                and manifest["relation_identity"]["policy_sha256"] != identity_sha256(policy))):
        raise ValueError("Existing relation export belongs to another policy or format")
    return bundle, manifest


def export_relations(rows, policy, cutoff, output, input_sha):
    from reco.cf import fit
    from ml.rec_model.relation_provenance import (
        FROZEN_RELATION_FORMAT, frozen_relation_version, identity_sha256, relation_times,
    )
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    marker = output / "result.json"
    if marker.exists():
        return checked_export(output, input_sha, cutoff, policy=policy)[0]
    neighbors, support = fit((event for event, _ in rows), cutoff, tuple(policy["cf_weights"]), policy)
    if not support["relations"]:
        raise ValueError("No supported relation pairs before the frozen cutoff")
    with TemporaryDirectory(dir=output) as temp:
        staged = Path(temp) / "bundle"
        staged.mkdir()
        write_json(staged / "neighbors.json", neighbors)
        # The frozen manifest binds the snapshot, shared sample and source files.
        # Include the actual CF support (including the last action) even if repeated
        # events leave the neighbor scores unchanged. These are distinct DB identities.
        identity = {"input_manifest_sha256": input_sha, "sample": "team", "cutoff_ts": cutoff,
                    "policy_sha256": identity_sha256(policy),
                    "neighbors_json_sha256": file_sha(staged / "neighbors.json"), "support": support}
        version = frozen_relation_version(identity)
        name = f"{cutoff}-{version}-team"
        with (staged / "item_neighbors.csv").open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["retriever_version", "source_item_id", "neighbor_item_id", "similarity", "neighbor_rank"])
            for item, pairs in neighbors.items():
                writer.writerows((version, item, neighbor, score, rank)
                                 for rank, (neighbor, score) in enumerate(pairs, 1))
        manifest = {"bundle_version": "replay-" + name, "retriever_version": version, "sample": "team",
                    "relation_export_format": FROZEN_RELATION_FORMAT, "relation_identity": identity,
                    "data_version": input_sha,
                    "retriever_snapshots": [{"version": version, "cutoff_ts": cutoff}],
                    "checksums": {file: file_sha(staged / file) for file in ("neighbors.json", "item_neighbors.csv")}}
        report = {"bundle": name, "sample": "team", "manifest_sha256": input_sha, "support": support,
                  "relation_export_format": FROZEN_RELATION_FORMAT, "relation_identity": identity,
                  "retriever_version": version, "bundle_version": manifest["bundle_version"],
                  "policy": policy, "relation_csv_sha256": manifest["checksums"]["item_neighbors.csv"],
                  "cutoff": datetime.fromtimestamp(cutoff, timezone.utc).isoformat()}
        relation_times(manifest, report)
        write_json(staged / "manifest.json", manifest)
        write_json(staged / "export_report.json", report)
        bundle = output / name
        checksums = {file: file_sha(staged / file) for file in
                     ("neighbors.json", "item_neighbors.csv", "manifest.json", "export_report.json")}
        if bundle.exists():
            # A prior task can stop after the atomic bundle rename but before its marker.
            if any(file_sha(bundle / file) != checksum for file, checksum in checksums.items()):
                raise ValueError("Interrupted relation export differs from the frozen input")
        else:
            staged.rename(bundle)
    with TemporaryDirectory(dir=output) as temp:
        staged_marker = Path(temp) / "result.json"
        write_json(staged_marker, {"input_manifest_sha256": input_sha, "cutoff": cutoff, "bundle": name,
                                  "relation_export_format": FROZEN_RELATION_FORMAT,
                                  "retriever_version": version, "checksums": checksums})
        staged_marker.replace(marker)
    return bundle
