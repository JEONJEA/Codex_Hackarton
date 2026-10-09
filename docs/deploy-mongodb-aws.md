# MongoDB Docker 이미지와 AWS 배포

GitHub Actions에서 이미지를 빌드하고 실제 MongoDB로 인증·권한·데이터 유지 검증을 한 뒤, 검증한 이미지를 ECR에 업로드하고 Systems Manager(SSM)로 EC2에 배포한다. 앱의 `MONGODB_URI` 설정과 연결된다. Python API와 프런트 서버 배포는 별도다.

```text
GitHub main push / 수동 실행
  → Docker build (MongoDB 8.0.32, linux/amd64)
  → 인증·앱 권한·데이터 유지 테스트
  → ECR에 불변 태그로 push
  → 이미지 digest를 SSM에 전달
  → EC2에서 ECR pull → MongoDB 교체 → 관리자·앱 인증 확인
                         └─ 암호화 EBS /srv/mongodb, XFS
```

기본 리전은 서울(`ap-northeast-2`), 서버는 `t3.small`, 데이터 디스크는 별도 암호화 `gp3` EBS 20 GiB다. 고정 공인 IPv4를 연결해 API의 접속 주소로 사용한다. 기본 보안 그룹은 인바운드를 닫아 두며, 외부 API 연결이 필요할 때만 `mongodb_client_cidr`에 신뢰하는 API의 고정 공인 IP(`/32` 권장)를 지정해 MongoDB 포트만 허용한다. MongoDB는 컨테이너에서 모든 인터페이스에 바인딩되지만 AWS 보안 그룹이 허용 IP를 제한한다. 인터넷 전체(`0.0.0.0/0`)는 허용하지 않는다. 공용 인터넷을 통한 MongoDB 연결은 TLS 또는 VPN을 추가하기 전까지 민감한 운영 데이터에 사용하지 않는다. EC2·EBS·공인 IPv4·Secrets Manager·ECR 사용 요금이 발생한다.

## 1. 로컬에서 실행

프로젝트 루트에서 PowerShell로 실행한다.

```powershell
Copy-Item .mongo.env.example .mongo.env
# .mongo.env의 root/app 비밀번호를 서로 다른 충분히 긴 임의 값으로 수정
docker compose --env-file .mongo.env -f compose.mongodb.yaml up -d --build
docker compose --env-file .mongo.env -f compose.mongodb.yaml ps
```

이미지만 빌드하려면:

```powershell
docker build --platform linux/amd64 -t appliance-mongodb:local docker/mongodb
```

앱의 `.env`:

```dotenv
MONGODB_URI=mongodb://appliance_app:APP_PASSWORD@127.0.0.1:27017/appliance_agent?authSource=appliance_agent&directConnection=true
MONGODB_DATABASE=appliance_agent
```

URI의 비밀번호에 예약 문자가 있으면 URL 인코딩한다. 아래 AWS 도구가 생성하는 비밀번호는 URI에 사용할 수 있는 문자로 구성된다. 로컬 `.mongo.env`는 Git에서 제외했다. 다른 컨테이너에서 앱을 실행하는 경우 같은 Docker 네트워크에 연결하고 호스트 이름을 `mongodb`로 지정한다.

`docker compose ... down` 후에도 named volume 데이터는 유지된다. `down -v`는 로컬 데이터를 삭제하므로 데이터 초기화가 필요한 경우에만 사용한다. 이 구성은 기존 로컬 `appliance-mongo` 컨테이너와 별도 볼륨을 사용하므로 기존 기록을 자동 이전하지 않는다. 27017 포트에 다른 MongoDB가 있으면 먼저 그 서버를 정지하거나 포트 매핑을 바꾼다.

## 2. AWS 인프라 최초 생성

AWS CLI v2, Terraform 1.10 이상, Python 3, AWS 관리자 또는 인프라 생성 권한이 있는 로그인 세션이 필요하다. AWS SSO를 사용한다면 먼저 `aws sso login --profile PROFILE` 후 `$env:AWS_PROFILE='PROFILE'`을 지정한다. 이 단계의 Terraform은 로컬 AWS 인증을 사용하며 GitHub 역할에 인프라 생성 권한은 부여하지 않는다.

```powershell
Copy-Item infra/mongodb/terraform.tfvars.example infra/mongodb/terraform.tfvars
# 저장소가 다르면 github_repository 변경
terraform -chdir=infra/mongodb init
terraform -chdir=infra/mongodb plan
terraform -chdir=infra/mongodb apply
```

생성 항목: 전용 VPC·서브넷·인터넷 게이트웨이·보안 그룹, EC2, 데이터 EBS, ECR, Secrets Manager secret 컨테이너, EC2 IAM 역할, GitHub OIDC IAM 역할.

AWS 계정에 `token.actions.githubusercontent.com` OIDC provider가 이미 있으면 `terraform.tfvars`의 `github_oidc_provider_arn`에 기존 ARN을 지정한다. 같은 provider를 다시 생성하면 AWS가 거부한다. OIDC 신뢰 조건은 기본적으로 이 저장소의 `main` 브랜치에만 한정한다. 다른 브랜치를 사용하면 `github_branch`와 워크플로의 `branches`, `github.ref` 조건을 함께 수정한다. GitHub Environment를 추가하면 OIDC `sub` 조건도 해당 Environment에 맞게 수정해야 한다.

`.terraform.lock.hcl`은 저장소에 포함해 provider 버전을 고정한다. 상태 파일과 `terraform.tfvars`는 Git에서 제외한다. 상태 파일은 다음 변경·복구에 필요하므로 보관한다. 팀 운영에서는 암호화한 S3 backend와 state lock 사용을 권장한다. 현재 구성에는 remote backend를 자동 생성하지 않는다.

EC2 최초 부팅은 패키지 설치와 EBS 연결에 수분이 걸릴 수 있다. 배포 스크립트는 준비 완료 표시를 최대 10분 기다린다. 부팅 오류는 SSM 접속 후 `/var/log/cloud-init-output.log`에서 확인한다.

## 3. 비밀번호 최초 생성

Terraform은 비밀번호를 만들지 않는다. 아래 도구로 secret 값을 한 번 저장한다. 관리자와 앱의 임의 비밀번호를 각각 생성하며 화면에는 출력하지 않는다.

```powershell
$mongoSecretArn = terraform -chdir=infra/mongodb output -raw secret_arn
python scripts/mongodb/create-secret.py --secret-arn $mongoSecretArn --region ap-northeast-2
```

Secret JSON 필드는 `root_username`, `root_password`, `app_username`, `app_password`, `database`다. 기본 DB는 `appliance_agent`, 앱 계정은 `appliance_app`이다. 최초 빈 데이터 볼륨에서 앱 계정을 만들고 이 DB의 `readWrite` 권한만 부여한다. EC2는 실행할 때 secret을 읽고 root만 접근 가능한 호스트 디렉터리에 보관하며 컨테이너에는 읽기 전용 파일로 연결한다. GitHub 역할에는 secret 읽기 권한을 부여하지 않는다.

초기화 도구는 값이 이미 있는 secret에 실행하는 것을 거부한다. 기존 데이터가 있는 경우 환경 변수나 secret 변경만으로 MongoDB 비밀번호가 바뀌지 않는다. 비밀번호 변경은 MongoDB 사용자 관리 명령과 secret 변경을 함께 진행해야 한다. 배포 전 기존 서버에 앱 계정으로 접속해 이 불일치를 검사한다. 초기화 도구는 동시에 여러 번 실행하지 않는다.

## 4. GitHub Actions 연결 및 배포

```powershell
terraform -chdir=infra/mongodb output -json github_variables
```

GitHub 저장소 **Settings → Secrets and variables → Actions → Variables**에 출력된 네 값을 등록한다. 비밀번호나 장기 AWS 액세스 키를 GitHub에 등록할 필요는 없다.

| Variable | 내용 |
| --- | --- |
| `AWS_REGION` | `ap-northeast-2` |
| `AWS_ROLE_ARN` | GitHub OIDC 역할 ARN |
| `ECR_REPOSITORY_URL` | 생성한 ECR 저장소 URL |
| `MONGODB_INSTANCE_ID` | 생성한 EC2 인스턴스 ID |

코드를 GitHub에 반영한 뒤 **Actions → Build and deploy MongoDB → Run workflow**에서 `main`을 선택한다. 이후 이미지·배포 스크립트·워크플로 변경을 `main`에 push하면 자동 배포한다. PR에서는 검증만 수행하고 AWS에 접근하지 않는다. 인프라 변경은 별도로 `terraform apply`하고 인스턴스 ID 등이 바뀌면 Variables도 갱신한 뒤 수동 배포한다.

ECR 태그에는 commit SHA, run ID, 재실행 횟수가 포함된다. 배포할 때는 태그 대신 `sha256` digest를 사용한다. 검증에 사용한 이미지를 artifact로 넘겨 배포 단계에서 다시 빌드하지 않는다. SSM 명령 전송 후 실제 원격 명령이 완료될 때까지 확인하며 실패하면 Actions도 실패한다. 동시 배포는 Actions concurrency와 서버의 `flock`으로 막는다.

## 5. 로컬 앱을 AWS MongoDB에 연결

로컬 AWS 계정에 SSM Session Manager 접속 권한과 secret 읽기 권한이 필요하다. AWS CLI용 [Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html)을 설치한 뒤 별도 PowerShell 창에서 터널을 유지한다.

```powershell
$mongoInstanceId = terraform -chdir=infra/mongodb output -raw instance_id
aws ssm start-session --region ap-northeast-2 --target $mongoInstanceId --document-name AWS-StartPortForwardingSession --parameters 'portNumber=27017,localPortNumber=27018'
```

로컬 27018은 기존 로컬 MongoDB와 충돌하지 않도록 선택했다. AWS Secrets Manager 콘솔에서 앱 계정 값을 확인하고 앱 `.env`의 연결 문자열을 설정한다.

```dotenv
MONGODB_URI=mongodb://appliance_app:APP_PASSWORD@127.0.0.1:27018/appliance_agent?authSource=appliance_agent&directConnection=true
MONGODB_DATABASE=appliance_agent
```

터널을 닫으면 DB 연결도 끊긴다. 이 방법은 로컬 개발·시연용이다. API를 AWS의 다른 EC2/ECS에서 장기 실행할 계획이면 VPC 네트워크, 앱 보안 그룹만 허용하는 DB 인바운드 규칙과 TLS 연결을 추가 설계해야 한다. 현재 구성은 EC2 같은 호스트의 앱 또는 SSM 터널을 통해 접속한다.

## 검증·운영·복구

```powershell
python -m unittest discover -s tests -p test_mongodb_pipeline.py
# Git Bash에서 실행하는 경우:
$env:MSYS_NO_PATHCONV='1'
& 'C:/Program Files/Git/bin/bash.exe' scripts/mongodb/smoke-test.sh appliance-mongodb:local
```

테스트는 임시 컨테이너·볼륨을 만들고 제거하며 인증 없는 접근 차단, 앱의 관리자 권한 차단, 읽기·쓰기, 컨테이너를 교체한 뒤 데이터 유지를 확인한다. 기존 DB와 호스트 포트는 사용하지 않는다.

EC2에서는 SSM 터미널에서 `sudo docker ps`, `sudo docker logs --tail 100 appliance-mongodb`로 상태를 확인한다. 성공한 이미지 digest는 `/opt/appliance-mongodb/deployed-image`에 기록한다. 배포는 기존 서버를 정지하고 새 컨테이너를 시작하므로 짧은 접속 중단이 발생한다. 교체한 이전 컨테이너는 `appliance-mongodb-previous`로 정지 상태에서 남긴다. 이전 컨테이너에는 최초 자격 증명과 설정이 그대로 연결된다.

실패 시 데이터 볼륨을 삭제하지 않고 Actions에 실패를 반환한다. MongoDB 저장 형식 호환성 때문에 자동 다운그레이드는 하지 않는다. 실패 원인을 로그에서 확인하고 버전·데이터 호환성을 검토한 뒤 복구한다. 이전 컨테이너를 복구할 수 있는 상황이라면 새 컨테이너를 정지·제거하고 이전 컨테이너 이름을 `appliance-mongodb`로 바꿔 시작한다. 두 컨테이너가 같은 데이터 디렉터리를 동시에 사용하면 안 된다.

데이터 EBS에는 `prevent_destroy`를 설정했다. Terraform destroy 또는 볼륨 교체 계획은 이 보호에 막히며, 서버 교체 시 기존 볼륨을 다시 연결한다. MongoDB 컨테이너는 호스트 재부팅 후 다시 실행되며 Docker는 데이터 파일시스템이 먼저 마운트되도록 설정했다. EC2가 교체되면 새 서버에 수동 워크플로를 실행해야 한다.

단일 서버 구성이라 서버/AZ 장애의 자동 전환은 없다. 자동 백업 정책도 포함하지 않았다. 실제 기록을 보관하기 전 MongoDB 백업·복구 또는 정지 후 EBS snapshot 절차를 정해야 한다. EBS는 컨테이너 교체 시 데이터를 유지하지만 백업을 대체하지 않는다. MongoDB 버전 변경 전 백업과 업그레이드·다운그레이드 조건을 확인한다. ECR 이미지와 EC2의 이전 이미지·자격 증명 디렉터리는 자동 정리하지 않으므로, 필요한 복구 버전을 보관한 후 정리한다.

공식 참고: [Mongo Docker 이미지 초기화·인증](https://hub.docker.com/_/mongo), [GitHub OIDC의 AWS 설정](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/oidc-in-aws), [EBS 파일시스템 및 마운트](https://docs.aws.amazon.com/ebs/latest/userguide/ebs-using-volumes.html), [SSM 세션·포트 전달](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-sessions-start.html).
