# kubernetes/ci-cd/backend/verify_model_case.py

| 항목 | 내용 |
|---|---|
| 경로 | [verify_model_case.py](../../../../../srcs/kubernetes/ci-cd/backend/verify_model_case.py) |
| 시그니처 | `class Objects` · `def Objects.__init__(self, objects)` · `def Objects.get_object(self, *, Bucket, Key)` · `def recommendation(case)` · `def recommendation.load(version, manifest)` · `def conversion(case)` |
| 파라미터 | `self` · `objects` · `Bucket` · `Key` · `case` · `version` · `manifest` |
| 호출 | `conversion` · `json.load` · `recommendation` · `BytesIO` · `BundleStorage` · `Objects` · `RequestBundles` · `ValueError` · `assets.predictor` · `np.asarray` · `np.isfinite` · `np.testing.assert_allclose` · `print` · `_read_components` · `prepare_ranking_assets` · `bundles._read_candidate` · `len` · `max` · `min` · `model.scorer.predict` · `np.allclose` · `np.any` · `probabilities.append` · `sequence_inputs` · `zip` |
| 기능 | Run inside the unmodified API image. Only synthetic object bytes cross the boundary. |
