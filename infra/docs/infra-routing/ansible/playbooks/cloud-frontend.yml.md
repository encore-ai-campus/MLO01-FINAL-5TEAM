# cloud-frontend.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/playbooks/cloud-frontend.yml](../../../../srcs/ansible/playbooks/cloud-frontend.yml) |
| 시그니처 | `ansible.builtin.import_playbook/`, `play/Deploy the AWS frontend and its independent Envoy ingress`, `ansible.builtin.assert/Check namespace and require an explicit reviewed frontend artifact`, `ansible.builtin.set_fact/Read only the rendered frontend manifest on the controller`, `ansible.builtin.assert/Check the rendered Service pair before applying any resource`, `ansible.builtin.command/Render the standalone Envoy on the Ansible controller`, `ansible.builtin.command/Apply the frontend and Envoy in one namespace`, `ansible.builtin.command/Wait for the frontend and the independent Envoy rollout`, `ansible.builtin.command/Discover ready local endpoints for the NodePort`, `ansible.builtin.assert/Only delegate to known worker inventory hosts`, `ansible.builtin.uri/Check the NLB health path on each worker with a ready Envoy` |
| 파라미터 | `controlplane`, `ns`, `kube`, `envoy_dir`, `expected_nodeport`, `expected_frontend`, `become`, `that`, `fail_msg`, `tags`, `frontend_docs`, `services`, `entry`, `upstream`, `argv`, `stdin`, `loop`, `url`, `status_code`, `follow_redirects`, `use_proxy`, `timeout`, `cloud_namespace`, `cloud_frontend_file` |
| 호출 | `ansible.builtin.import_playbook`, `cloud-inventory.yml`, `play`, `ansible.builtin.assert`, `ansible.builtin.set_fact`, `ansible.builtin.command`, `kubectl kustomize`, [AWS Envoy](../roles/cloud_frontend/files/frontend-envoy/kustomization.yaml.md), `ansible.builtin.uri` |
| 기능 | 검토한 AWS 프론트와 독립 Envoy를 배포하고 Ready 워커의 NodePort를 확인한다. |
