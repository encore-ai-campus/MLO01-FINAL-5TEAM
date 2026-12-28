# kubernetes/ci-cd/backend/make_model_case.py

| 항목 | 내용 |
|---|---|
| 경로 | [make_model_case.py](../../../../../srcs/kubernetes/ci-cd/backend/make_model_case.py) |
| 시그니처 | `def digest(data)` · `def recommendation(root, generation)` · `def conversion(root, generation)` · `def train_pair(generation)` |
| 파라미터 | `data` · `root` · `generation` |
| 호출 | `json.dump` · `train_pair` · `sha256` · `FEATURES.index` · `digest` · `encode` · `files.items` · `fit_ranker` · `input_code_receipt` · `len` · `load_policy` · `load_targets` · `manifest.decode` · `np.zeros` · `objects.update` · `parts.items` · `parts.update` · `probe.tolist` · `ranker.model_to_string` · `ranker.predict` · `recommendation_files` · `recommendation_report` · `selection_artifacts` · `v.decode` · `LogisticModel.load` · `bundle.predict` · `cal.write_bytes` · `fit_calibration` · `fit_logistic` · `json.loads` · `matrix` · `model.predict` · `np.asarray` · `path.read_bytes` · `payload.decode` · `purchase_payload` · `small_rows` · `Path` · `TemporaryDirectory` · `conversion` · `recommendation` · `redirect_stdout` |
| 기능 | Run inside ml-train. Emit only a small synthetic model exchange on stdout. |
