# 한국 무료 클라우드 VM (Oracle Cloud) + GitHub Self-hosted Runner 구축 가이드

`ice.go.kr`은 GitHub Actions 기본 러너(해외 IP)에서 `/law/main.do`로 차단되므로, **Oracle Cloud Always Free 한국 리전(서울/춘천) 무료 VM**을 GitHub Self-hosted Runner로 연결하면 **24시간 무료로 매시간 정각 `ice.go.kr`을 직접 수집**할 수 있습니다.

> **보안 안내**: 이 저장소는 공개(Public)이지만, 워크플로우(`.github/workflows/update-jobs.yml`)는 `schedule`과 `workflow_dispatch`로만 실행되며 `pull_request` 트리거를 사용하지 않아 외부 사용자가 러너에서 임의 코드를 실행할 수 없습니다. 또한 Self-hosted Runner는 아웃바운드 HTTPS(443)로만 GitHub에 연결하므로 VM에 **별도 인바운드 포트를 열 필요가 없습니다.**

---

## 1단계: Oracle Cloud Always Free 한국 VM 생성

1. [Oracle Cloud Free Tier](https://www.oracle.com/kr/cloud/free/) 가입 시 **홈 리전(Home Region)**을 반드시 **한국 중부(춘천, `ap-chuncheon-1`)** 또는 **한국 중앙(서울, `ap-seoul-1`)**으로 선택합니다.
   - *참고*: 가입 후 홈 리전은 변경할 수 없으므로 처음부터 서울/춘천으로 선택해야 합니다.
2. 콘솔 → **컴퓨트(Compute) → 인스턴스(Instances) → 인스턴스 생성(Create Instance)** 클릭:
   - **이름**: `incheon-jobs-runner`
   - **이미지(Image)**: `Canonical Ubuntu 24.04` (또는 `22.04`)
   - **구성(Shape)** — Always Free 적격(무료) 중 선택:
     - `VM.Standard.E2.1.Micro` (AMD x64, 1/8 OCPU, 1GB RAM) — 가볍고 생성 성공률이 높음
     - 또는 `VM.Standard.A1.Flex` (Ampere ARM64, 1 OCPU, 6GB RAM) — 여유 리소스
   - **SSH 키**: `새 키 쌍 생성` 후 **프라이빗 키(.key) 저장**
   - **네트워킹**: 기본 VCN + **공용 IPv4 주소 할당(Assign a public IPv4 address)** 선택
3. 인스턴스가 `실행 중(Running)`이 되면 표시된 **공용 IP 주소**로 SSH 접속합니다:
   ```bash
   chmod 400 ssh-key-*.key
   ssh -i ssh-key-*.key ubuntu@<VM_공용_IP>
   ```

---

## 2단계: GitHub Self-hosted Runner 등록 토큰 발급

1. 아래 페이지로 이동합니다:
   - https://github.com/jbmath-dot/incheon-teacher-jobs/settings/actions/runners/new
2. 페이지의 **Configure** 섹션에 표시된 `--token` 뒤의 문자열(예: `AXXXXXXXXXXXXXXXXXXXXXXXXXXXX`)을 복사합니다. *(토큰은 1시간 동안 유효합니다.)*

---

## 3단계: VM에서 원클릭 설치 실행

SSH로 접속한 Oracle Cloud Ubuntu VM에서 아래 명령을 실행합니다 (`<RUNNER_TOKEN>`에 2단계에서 복사한 토큰 입력):

```bash
curl -fsSL https://raw.githubusercontent.com/jbmath-dot/incheon-teacher-jobs/main/scripts/setup-korea-runner.sh -o setup-korea-runner.sh
chmod +x setup-korea-runner.sh
./setup-korea-runner.sh <RUNNER_TOKEN>
```

이 스크립트가 자동으로 수행하는 작업:
- CPU 아키텍처(`x64` / `arm64`) 자동 감지
- `python3`, `python3-venv`, `git`, `jq` 등 필수 패키지 설치
- `ice.go.kr` 직접 접속 가능 여부(해외 IP 차단 없음) 사전 확인
- 최신 GitHub Actions Runner 다운로드 및 `korea` 라벨로 등록
- `systemd` 서비스 등록 및 시작 (SSH 종료 및 VM 재부팅 후에도 24시간 자동 유지)

---

## 4단계: 한국 러너 활성화 (`USE_KOREA_RUNNER = true`)

1. https://github.com/jbmath-dot/incheon-teacher-jobs/settings/actions/runners 에서 `oracle-korea-runner` 상태가 **`Idle` (초록불)**인지 확인합니다.
2. https://github.com/jbmath-dot/incheon-teacher-jobs/settings/variables/actions 에서 **`USE_KOREA_RUNNER`** 변수 값을 **`true`**로 변경합니다.
3. https://github.com/jbmath-dot/incheon-teacher-jobs/actions/workflows/update-jobs.yml 에서 **Run workflow**를 1회 실행하여 `ice.go.kr` 직접 수집 결과를 확인합니다.

---

## 장애 시 즉시 원복 (Fallback 전환)

한국 VM이 점검 등으로 중단된 경우, `USE_KOREA_RUNNER` 값을 **`false`**로 변경하면 즉시 기존 GitHub 호스팅(`ubuntu-latest`) 대체 수집(나라일터 · 인천일자리플랫폼)으로 복귀합니다.
