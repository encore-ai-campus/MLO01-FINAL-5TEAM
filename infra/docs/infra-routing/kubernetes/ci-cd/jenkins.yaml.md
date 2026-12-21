# kubernetes/ci-cd/jenkins.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [jenkins.yaml](../../../../srcs/kubernetes/ci-cd/jenkins.yaml) |
| 시그니처 | `Namespace/ci-cd` · `PersistentVolume/onprem-jenkins-home` · `PersistentVolumeClaim/jenkins-home` · `ServiceAccount/jenkins-controller` · `ServiceAccount/jenkins-agent` · `Role/jenkins-controller` · `RoleBinding/jenkins-controller` · `ConfigMap/jenkins-config` · `Service/jenkins` · `Deployment/jenkins` |
| 파라미터 | `v1` · `storageClassName=` · `ci-cd` · `ReadWriteOnce` · `10Gi` · `rbac.authorization.k8s.io/v1` · `create` · `delete` · `get` · `list` · `patch` · `update` · `watch` · `pods` · `pods/exec` · `pods/log` · `events` · `plugins.txt` · `jenkins.yaml` · `port=8080` · `targetPort=http` · `apps/v1` · `replicas=1` · `serviceAccountName=jenkins-controller` · `jenkins` · `JAVA_OPTS` · `CASC_JENKINS_CONFIG` · `JENKINS_ADMIN_PASSWORD` · `requests.cpu=250m` · `requests.memory=1Gi` · `limits.memory=2Gi` · `install-plugins` · `requests.memory=512Mi` · `password` · `containerPort=8080` · `port=http` |
| 호출 | `jenkins-controller` · `app=jenkins` · `jenkins/jenkins:2.580.3-jdk21` · `jenkins-admin` · `jenkins-home` · `jenkins-config` |
| 기능 | `Namespace/ci-cd` · `PersistentVolume/onprem-jenkins-home` · `PersistentVolumeClaim/jenkins-home` · `ServiceAccount/jenkins-controller`의 클러스터 리소스 구성을 정의한다. |
