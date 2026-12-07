#!/usr/bin/env bash
set -euo pipefail

# =============================================================================
# 인천 기간제교사 채용 알리미 - 한국 IP GitHub Self-hosted Runner 자동 설치 스크립트
# 대상 OS: Ubuntu 22.04 / 24.04 (Oracle Cloud 서울/춘천 ARM64·x64 및 일반 리눅스 VM)
#
# 사용법:
#   ./setup-korea-runner.sh <GITHUB_RUNNER_TOKEN> [RUNNER_NAME]
#
# 토큰 발급 경로:
#   https://github.com/jbmath-dot/incheon-teacher-jobs/settings/actions/runners/new
# =============================================================================

REPO_URL="${REPO_URL:-https://github.com/jbmath-dot/incheon-teacher-jobs}"
RUNNER_TOKEN="${1:-}"
RUNNER_NAME="${2:-oracle-korea-runner}"
RUNNER_LABELS="${RUNNER_LABELS:-korea}"
RUNNER_DIR="${RUNNER_DIR:-$HOME/actions-runner}"

if [[ -z "$RUNNER_TOKEN" ]]; then
  echo "사용법: $0 <GITHUB_RUNNER_TOKEN> [RUNNER_NAME]"
  echo "토큰 발급: ${REPO_URL}/settings/actions/runners/new"
  exit 1
fi

if [[ "$EUID" -eq 0 ]]; then
  echo "[오류] root 계정이 아닌 일반 사용자(예: ubuntu)로 실행해 주세요."
  exit 1
fi

# 1. CPU 아키텍처 자동 감지 (Oracle Cloud Ampere ARM64 / AMD x64 모두 지원)
ARCH_RAW="$(uname -m)"
case "$ARCH_RAW" in
  x86_64)  RUNNER_ARCH="x64" ;;
  aarch64|arm64) RUNNER_ARCH="arm64" ;;
  *)
    echo "[오류] 지원하지 않는 아키텍처입니다: $ARCH_RAW"
    exit 1
    ;;
esac
echo "[1/6] 아키텍처 확인: ${ARCH_RAW} -> linux-${RUNNER_ARCH}"

# 2. 필수 패키지 설치
echo "[2/6] 필수 패키지 설치 (curl, git, jq, python3, python3-venv)..."
sudo apt-get update -y
sudo apt-get install -y curl git jq python3 python3-venv python3-pip ca-certificates tar

# 3. 한국 IP 및 ice.go.kr 직접 접속 가능 여부 사전 검증
echo "[3/6] ice.go.kr 직접 접속(해외 IP 차단 여부) 검증 중..."
ICE_PROBE="$(curl -sSLk --max-time 15 "https://www.ice.go.kr/ice/na/ntt/selectNttList.do?mi=10997&bbsId=1981" | head -c 1000 || true)"
if echo "$ICE_PROBE" | grep -q "/law/main.do"; then
  echo "[경고] 현재 VM에서 ice.go.kr이 /law/main.do로 리다이렉트됩니다. 한국 리전(서울/춘천) VM인지 확인해 주세요."
  echo "       계속 설치를 진행하지만, 실행 시 자동으로 대체 소스(나라일터·인천일자리플랫폼)로 전환됩니다."
elif [[ -z "$ICE_PROBE" ]]; then
  echo "[경고] ice.go.kr 응답을 받지 못했습니다. 네트워크/방화벽 아웃바운드 설정을 확인해 주세요."
else
  echo "[확인] ice.go.kr 직접 접속 정상! (해외 IP 차단 없음)"
fi

# 4. 최신 GitHub Actions Runner 다운로드
echo "[4/6] 최신 GitHub Actions Runner 다운로드..."
mkdir -p "$RUNNER_DIR"
cd "$RUNNER_DIR"

LATEST_TAG="$(curl -fsSL https://api.github.com/repos/actions/runner/releases/latest | jq -r '.tag_name')"
RUNNER_VER="${LATEST_TAG#v}"
TARBALL="actions-runner-linux-${RUNNER_ARCH}-${RUNNER_VER}.tar.gz"
DOWNLOAD_URL="https://github.com/actions/runner/releases/download/${LATEST_TAG}/${TARBALL}"

if [[ ! -f "./config.sh" ]]; then
  curl -fL "$DOWNLOAD_URL" -o "$TARBALL"
  tar xzf "$TARBALL"
  rm -f "$TARBALL"
else
  echo "이미 설치된 runner 바이너리를 재사용합니다: $RUNNER_DIR"
fi

# Ubuntu 22.04/24.04 .NET 런타임 의존성 설치
if [[ -f "./bin/installdependencies.sh" ]]; then
  sudo ./bin/installdependencies.sh
fi

# 5. Runner 등록 (라벨: korea)
echo "[5/6] GitHub Self-hosted Runner 등록 중 (이름: ${RUNNER_NAME}, 라벨: ${RUNNER_LABELS})..."
if [[ -f "./svc.sh" ]] && sudo ./svc.sh status >/dev/null 2>&1; then
  sudo ./svc.sh stop || true
  sudo ./svc.sh uninstall || true
fi

./config.sh \
  --url "$REPO_URL" \
  --token "$RUNNER_TOKEN" \
  --name "$RUNNER_NAME" \
  --labels "$RUNNER_LABELS" \
  --work "_work" \
  --unattended \
  --replace

# 6. systemd 서비스 등록 및 자동 시작 (재부팅 시 자동 실행)
echo "[6/6] systemd 서비스 등록 및 시작..."
sudo ./svc.sh install
sudo ./svc.sh start
sudo ./svc.sh status

echo ""
echo "======================================================================"
echo " 설치 완료! 한국 IP Self-hosted Runner가 24시간 백그라운드 실행 중입니다."
echo "======================================================================"
echo "다음 단계:"
echo "  1) GitHub 저장소 → Settings → Actions → Runners 에서 '${RUNNER_NAME}' (Idle) 확인"
echo "  2) GitHub 저장소 → Settings → Secrets and variables → Actions → Variables 에서"
echo "     USE_KOREA_RUNNER 값을 'true'로 변경"
echo "  3) Actions 탭 → 'Update Incheon Teacher Jobs' → Run workflow로 1회 테스트 실행"
