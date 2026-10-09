# Python API AWS 배포

MongoDB가 이미 배포된 `appliance-mongodb` EC2에 Python FastAPI를 별도 컨테이너로 배포한다. API 컨테이너는 host 네트워크를 사용해 MongoDB에 `127.0.0.1:27017`로 연결한다. Chroma 색인과 Word 결과서는 MongoDB용 암호화 EBS의 `/srv/mongodb/api-data`와 `/srv/mongodb/api-reports`에 저장한다.

## 최초 설정

Terraform을 실행한 AWS 계정과 프로젝트 루트에서 실행한다. Terraform은 API용 ECR 저장소와 Secrets Manager secret을 만들고 GitHub/EC2 IAM 권한을 갱신한다. EC2는 교체하지 않는다.

```bash
terraform -chdir=infra/mongodb plan
terraform -chdir=infra/mongodb apply
terraform -chdir=infra/mongodb output -json github_variables
```

출력에서 아래 두 값을 GitHub 저장소의 **Settings → Secrets and variables → Actions → Variables**에 추가한다. 기존 공통 변수인 `AWS_REGION`, `AWS_ROLE_ARN`, `MONGODB_INSTANCE_ID`도 사용한다.

| Variable | 출력값 |
| --- | --- |
| `API_ECR_REPOSITORY_URL` | `github_variables`의 같은 이름 값 |
| `API_SECRET_ARN` | `github_variables`의 같은 이름 값 |

GitHub **Actions Secrets**에는 `OPENAI_API_KEY`가 있어야 한다. 워크플로가 이 키를 AWS Secrets Manager에 저장하고 EC2에서만 읽게 한다. 키를 Docker 이미지나 코드 저장소에 넣지 않는다.

## 배포

`main`에서 `agent/`, `rag/`, `docs/`, `pyproject.toml`, `uv.lock`, API Dockerfile 또는 배포 파일을 변경해 push하면 `Build and deploy Python API`가 빌드·배포한다. 최초 배포는 **Actions → Build and deploy Python API → Run workflow**에서 `main`을 선택한다.

수동 실행 시 `OPENAI_API_KEY`를 포함해 설정값을 확인하고, API 이미지를 ECR에 올린 뒤 SSM으로 EC2에 배포한다. 배포 과정은 `/options` health check가 통과할 때까지 기다리고, 실패하면 이전 API 컨테이너를 복구한다.

## 접근

API는 EC2에서 `0.0.0.0:8000`으로 실행되지만 보안 그룹은 8000 인바운드를 허용하지 않는다. 현재 애플리케이션에는 로그인·인증이 없으므로 외부에 바로 공개하지 않는다. EC2에서 확인할 때는 SSM 포트 포워딩을 사용한다.

```bash
instance_id=$(terraform -chdir=infra/mongodb output -raw instance_id)
aws ssm start-session --region ap-northeast-2 --target "$instance_id" \
  --document-name AWS-StartPortForwardingSession \
  --parameters '{"portNumber":["8000"],"localPortNumber":["8000"]}'
```

그 뒤 로컬에서 `http://127.0.0.1:8000/docs`를 연다. 브라우저 프런트를 별도 호스팅하거나 API를 외부 공개하기 전에는 HTTPS, 인증, 허용할 네트워크 범위를 정해야 한다. `t3.small`에서 MongoDB와 API가 자원을 공유하므로 색인·진단 중 메모리 사용량을 살핀다.
