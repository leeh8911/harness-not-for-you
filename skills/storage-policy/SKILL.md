---
name: storage-policy
description: >-
  Decide where large or non-critical data goes (rosbag/mcap simulation output, caches, report artifacts, Docker output volumes) using a per-machine `~/.agent-harness/storage.json`, and keep Docker and system-drive usage from exploding.
  Use when a command or task will write many GB (ros2 bag record, simulation runs, docker build/run/compose, large exports, caches), when the system drive is low on space, when an external drive may be disconnected, or when the storage-advisor hook warns.
  Do not use for small source edits or for deciding what counts as core project data inside a repository.
---

# 스토리지 정책 (외부 대용량 저장소와 Docker 용량 관리)

시스템 드라이브(보통 `C:`)는 용량이 작습니다. 핵심 작업물은 그대로 두고, 크고 다시 만들 수 있는 데이터는 사용자가 정한 외장 또는 보조 드라이브에 저장합니다. 위치는 기기와 사용자마다 다르므로 저장소 규칙, 스크립트, 코드에 드라이브 문자나 사용자 이름을 고정해서 쓰지 않습니다.

## 1. 기기별 설정 파일 `~/.agent-harness/storage.json`

이 파일은 기기 로컬 전용이며 커밋하거나 동기화하지 않습니다. 파일이 없으면 수 GB 이상을 쓰기 전에 사용자에게 저장 위치를 한 번 묻고, 경로를 임의로 정하지 않습니다.

```json
{
  "bulk_root": "D:\\agent-bulk",
  "min_free_gb": 20,
  "paths": {
    "sim_results": "sim_results",
    "cache": "cache",
    "reports": "reports",
    "docker_outputs": "docker_outputs"
  }
}
```

WSL에서는 같은 위치를 `/mnt/<drive>/...` 형태로 쓰고, 기기별로 다르게 지정하려면 `bulk_root`를 객체로 씁니다.

```json
{ "bulk_root": { "windows": "D:\\agent-bulk", "wsl": "/mnt/d/agent-bulk" } }
```

| 키 | 의미 |
| --- | --- |
| `bulk_root` | 외장 또는 보조 드라이브의 루트 폴더입니다. 문자열이면 Windows 드라이브 경로와 WSL의 `/mnt/<drive>` 경로가 서로 자동 변환되어 양쪽에서 같은 값을 쓸 수 있습니다. |
| `min_free_gb` | 시스템 드라이브 여유 공간이 이 값(GB)보다 작으면 경고합니다. 기본값은 `20`입니다. WSL에서는 `/`와 함께 Windows C 드라이브(`/mnt/c`)도 점검합니다. |
| `paths.<용도>` | 용도별 하위 폴더입니다. `bulk_root` 기준 상대 경로이며 절대 경로도 허용합니다. 생략하면 용도 이름을 그대로 씁니다. 용도는 `sim_results`, `cache`, `reports`, `docker_outputs`입니다. |

`paths.<용도>`에 절대 경로를 쓰면 `bulk_root`와 다른 드라이브도 용도별로 지정할 수 있습니다. 예를 들어 `"sim_results": "E:\\bags"`는 WSL에서 `/mnt/e/bags`로 해석됩니다. `storage-advisor` 훅은 실행하는 명령이 실제로 쓰는 용도의 최종 경로만 점검합니다(아래 3절). 점검할 때는 `bulk_root`와 `bulk_root` 밖의 절대 경로를 각각 별도 저장 위치로 보고, 존재 여부와 해당 장치의 여유 공간(`min_free_gb`)을 확인합니다. `ros2 bag record -o`는 설정된 `sim_results` 경로 아래인지 비교합니다.

### 최초 생성 (Windows와 WSL)

Windows와 WSL은 홈 디렉터리가 서로 다르므로 **각각 자기 홈 아래에 파일이 필요합니다.** `bulk_root`를 문자열로 쓰면 어느 쪽에서든 같은 값으로 해석됩니다. 파일은 사용자가 저장 위치를 확인한 뒤에만 만들고, 이미 있으면 덮어쓰지 않습니다.

- Windows (`%USERPROFILE%\.agent-harness\storage.json`):
  ```powershell
  $dir = Join-Path $HOME ".agent-harness"; New-Item -ItemType Directory -Force $dir | Out-Null
  $cfg = Join-Path $dir "storage.json"
  if (-not (Test-Path -LiteralPath $cfg)) { Set-Content -LiteralPath $cfg -Encoding utf8 '{"bulk_root": "D:\\agent-bulk", "min_free_gb": 20}' }
  ```
- WSL (`~/.agent-harness/storage.json`):
  ```bash
  mkdir -p ~/.agent-harness
  [ -e ~/.agent-harness/storage.json ] || printf '%s\n' '{"bulk_root": "/mnt/d/agent-bulk", "min_free_gb": 20}' > ~/.agent-harness/storage.json
  ```

**용도별 `paths.<용도>`에 절대 경로가 있으면 그 경로가 항상 `bulk_root` 하위 경로보다 우선합니다.** 이 문서의 `bulk_root/...` 예시는 해당 용도가 상대 경로(기본값)일 때의 위치이며, 절대 경로를 지정한 용도는 `bulk_root` 부분을 그 경로로 바꿔 읽습니다. 절대 경로가 없을 때는 `bulk_root`, `paths.<용도>`, `<프로젝트>/<실행 ID>/` 순서로 이어 붙여 정합니다. 하위 폴더는 필요할 때 만들어도 되지만 **`bulk_root` 자체는 만들지 않습니다.** 루트가 없다면 대개 드라이브가 연결되지 않은 상태입니다.

## 2. 무엇을 어디에 둘 것인가

| 시스템 드라이브에 유지(핵심) | `bulk_root`로 보냄(비핵심, 대용량, 재생성 가능) |
| --- | --- |
| 소스, git 저장소, 워크스페이스(`build/`, `install/`, `log/`, `target/` 포함), 설정, 작은 테스트 데이터 | `sim_results`: 시뮬레이션과 현장 주행의 `mcap`/rosbag 출력, 재생용 로그 |
| 다시 만들 수 없는 직접 수집·정리한 데이터셋 | `cache`: 위치를 옮길 수 있는 패키지, 빌드, 모델, 다운로드 캐시 |
| 사용자에게 전달해야 하는 최종 결과 파일 | `reports`: 고해상도 렌더링, 영상, 그래프, 보고서 첨부 자료 |
| 로봇이나 서비스가 부팅할 때 필요한 파일 | `docker_outputs`: 컨테이너가 쓰는 파일(외부 경로로의 bind mount, 4절 참고) |

### 캐시 위치 지정

캐시는 도구가 지원하는 환경변수나 설정으로 `bulk_root/cache/<도구>/` 아래로 옮깁니다. `paths.cache`에 별도 절대 경로를 지정했다면 `<bulk_root>/cache` 대신 그 경로를 우선 사용합니다. 예시는 다음과 같습니다.

| 도구 | 설정 |
| --- | --- |
| pip | `PIP_CACHE_DIR=<bulk_root>/cache/pip` |
| uv | `UV_CACHE_DIR=<bulk_root>/cache/uv` |
| Hugging Face | `HF_HOME=<bulk_root>/cache/huggingface` |
| PyTorch | `TORCH_HOME=<bulk_root>/cache/torch` |
| npm | `npm_config_cache=<bulk_root>/cache/npm` |
| ccache | `CCACHE_DIR=<bulk_root>/cache/ccache` |
| conda | `CONDA_PKGS_DIRS=<bulk_root>/cache/conda-pkgs` |

캐시 경로는 **프로젝트 또는 도구 단위로 고정해 재사용**합니다. 실행 ID마다 따로 두면 같은 내용이 중복되어 오히려 용량이 늘고 캐시 효과도 사라집니다. 실행 ID별 분리는 `sim_results`, `reports`처럼 결과물에만 씁니다. 환경변수는 해당 세션 또는 명령에만 적용하고, 사용자 전역 환경 설정은 승인 없이 바꾸지 않습니다.

### 빌드 산출물은 옮기지 않습니다

`colcon build`의 `build/`, `install/`, `log/`와 Rust의 `target/` 같은 일반 빌드 산출물은 **기존 워크스페이스(프로젝트 폴더)에 그대로 둡니다.** 이 폴더들은 상대 경로와 소스 위치를 전제로 동작하므로 경로를 바꾸면 빌드와 `source install/setup.*`가 깨지기 쉽고, 외장 드라이브가 분리되면 작업 전체가 멈춥니다. 외부 저장소로 분리하는 대상은 이동할 수 있는 캐시(`ccache`, `pip`, `uv`, `conda` 패키지 캐시, 모델 다운로드 캐시 등)와 결과물(`sim_results`, `reports`, `docker_outputs`)뿐입니다. 빌드 산출물이 커져서 문제라면 위치를 옮기지 말고 용량을 보고한 뒤 사용자 승인을 받아 `colcon clean`이나 해당 폴더 정리를 제안합니다.

분류가 애매하면 사용자에게 묻습니다. 디렉터리를 심볼릭 링크로 몰래 바꾸기보다 출력 옵션(`ros2 bag record -o <경로>`, `-v <호스트 경로>:/out`, 도구의 `--output-dir`, 캐시 환경변수)으로 명시적으로 지정합니다.

### 처음부터 외부 저장소에 쓰기

대용량 데이터는 **처음부터 해당 용도의 최종 저장 경로(3절 정의: `paths.<용도>` 절대 경로 우선, 없으면 `bulk_root` 아래)에 기록하는 것을 기본 원칙으로 합니다.** WSL 안쪽(`/home`, `/tmp` 등)에 먼저 쓰고 나중에 옮기는 방식은 권장하지 않습니다. WSL의 가상 디스크(`ext4.vhdx`)도 보통 C 드라이브에 있어서 작업 중에 C 여유 공간이 다시 급격히 줄 수 있기 때문입니다.

성능이나 파일 시스템 제약 때문에 임시 로컬 기록이 불가피하다면 먼저 아래를 확인하고, 하나라도 맞지 않으면 쓰지 말고 사용자에게 보고합니다.

1. 임시 경로가 실제로 어느 저장 장치에 있는지 확인합니다. Windows에서는 경로의 드라이브(`Get-PSDrive`)를, WSL에서는 `df -h <경로>`를 봅니다. 기본 설치 환경에서는 `/`가 C 드라이브 위의 가상 디스크(`ext4.vhdx`)에 있고 `/mnt/c`는 C 드라이브 그 자체입니다. WSL 배포판을 다른 드라이브로 옮겼다면 `df`로 실제 위치를 확인합니다.
2. 예상 최대 용량을 사용자에게 확인하거나 이전 실행 기록으로 추정합니다.
3. 그 용량을 쓰고도 해당 장치의 여유 공간이 `min_free_gb` 이상 남는지 확인합니다.
4. 작업이 끝나면 즉시 최종 저장 경로로 옮기고, 임시 파일은 사용자가 확인한 뒤에 정리합니다.

## 3. 외장하드가 없거나 시스템 드라이브가 부족할 때

먼저 **현재 작업에 해당하는 용도의 최종 저장 경로**를 정합니다. 용도는 작업이 만드는 데이터의 종류로 고릅니다(`ros2 bag record`는 `sim_results`, Docker 출력은 `docker_outputs`, 패키지·빌드 캐시는 `cache`, 영상·보고 자료는 `reports`). 최종 저장 경로는 **`paths.<용도>`에 절대 경로가 있으면 그 경로, 없으면 `bulk_root/<paths.<용도>의 상대 경로 또는 용도 이름>`**입니다. 아래 확인은 모두 이 최종 저장 경로를 기준으로 합니다. `bulk_root`와 다른 드라이브를 절대 경로로 지정한 용도는 그 드라이브를 기준으로 확인합니다.

1. 대용량 쓰기 전에 두 가지를 확인합니다.
   - 최종 저장 경로가 존재하고 **실제로 쓸 수 있는지**를 봅니다. 아직 없는 하위 폴더는 그 부모가 연결된 드라이브 위에 있을 때만 만들고, 드라이브나 `bulk_root` 자체는 만들지 않습니다. 존재만으로는 읽기 전용 마운트나 권한 문제를 걸러낼 수 없으므로 임시 파일을 만들었다 지우는 방식으로 확인합니다.
     - 확인용 파일은 매번 고유한 이름으로 새로 만들고, 이번 확인에서 직접 만든 파일만 삭제합니다. 고정 파일명이나 `-Force`는 기존 파일을 덮어쓰거나 지울 수 있으므로 쓰지 않습니다.
     - PowerShell: 폴더가 있을 때만 확인용 파일을 만들고, 만들기에 실패하면 쓰기 불가로 봅니다.
       ```powershell
       if (Test-Path -LiteralPath $root -PathType Container) {
         $probe = Join-Path $root ([System.IO.Path]::GetRandomFileName())
         try { New-Item -ItemType File -Path $probe -ErrorAction Stop | Out-Null; Remove-Item -LiteralPath $probe; 'writable' }
         catch { 'not writable' }
       } else { 'missing' }
       ```
     - bash: `mktemp`가 고유한 새 파일을 만들 때만 통과하며, 만든 파일만 지웁니다.
       ```bash
       [ -d "$root" ] && probe=$(mktemp "$root/.probe.XXXXXX") && rm -- "$probe" && echo writable || echo "missing or not writable"
       ```
   - 최종 저장 경로가 놓인 장치의 여유 공간과 시스템 드라이브(WSL에서는 `/`와 `/mnt/c` 모두)의 여유 공간이 모두 `min_free_gb`보다 큰지 봅니다. 쓸 용량을 알고 있다면 그 용량을 쓰고도 남는지 함께 봅니다.
2. 최종 저장 경로에 접근할 수 없으면 **중단하고 보고합니다.** C 드라이브나 다른 폴더로 임의로 돌려 쓰지 않고, 드라이브 루트나 `bulk_root`를 새로 만들지도 않습니다. WSL에서 `/mnt/<드라이브 문자>`가 마운트되지 않은 빈 디렉터리로 남아 있는 경우도 같은 상태로 봅니다.
3. 최종 저장 경로의 장치나 시스템 드라이브의 여유 공간이 `min_free_gb` 미만이면 새 대용량 쓰기를 시작하지 않습니다. 남은 용량, 큰 항목 후보(`docker system df`, 워크스페이스의 `build/install/log`는 옮기지 않고 용량만 보고, 캐시)를 보고하고 정리 방안을 제안합니다. 일괄 삭제와 prune은 사용자의 명시적 승인이 필요합니다.
4. 세션이 길면 사용자가 정한 내용을 프로젝트의 `.agent/decisions.md`에 기록합니다.

`storage-advisor` 훅은 `docker build|run|pull`, `docker compose up|build|run`, `ros2 bag record`, `colcon build`, `ffmpeg`, `pip|uv pip|conda install` 실행 전에 경고만 하고 명령을 막지 않습니다. 도움말·버전 조회(`--help`, `--version`, `ffmpeg -formats` 등)는 대상이 아닙니다.
- 명령 종류별로 쓰는 용도 경로가 하나도 해석되지 않으면 저장 위치를 확인하라는 안내를 냅니다. `ros2 bag record`는 `sim_results`, `docker` 계열은 `docker_outputs` 또는 `cache`, `pip`·`uv`·`conda`는 `cache`, `ffmpeg`은 `reports` 또는 `sim_results`가 필요합니다. `bulk_root`가 있으면 모든 용도가 해석되고, 없으면 해당 용도에 절대 경로가 있어야 합니다. 훅은 드라이브를 대신 고르지 않습니다.
- **점검은 명령이 실제로 쓰는 용도의 최종 경로만 대상으로 합니다.** 예를 들어 `pip install`은 `cache`만 보므로 `reports` 경로가 분리되어 있어도 경고하지 않고, 해당 용도가 모두 절대 경로이면 사용하지 않는 `bulk_root` 상태도 보지 않습니다.
- `bulk_root`(상대 경로 용도가 있을 때)와 `bulk_root` 밖의 절대 경로 용도는 각각 별도 저장 위치로 보고 존재 여부와 해당 장치의 여유 공간을 점검합니다. `ros2 bag record -o`는 설정된 `sim_results` 경로 아래인지 비교합니다.
- **`colcon build`는 시스템 드라이브 여유 공간만 점검합니다.** 외부 저장소 미설정, 분리, `storage.json` 오류 경고는 내지 않습니다. 빌드 산출물은 워크스페이스에 두기 때문입니다(2절 "빌드 산출물은 옮기지 않습니다").
- `docker run`/`docker compose run`의 `--rm`, `--restart`, `--help`는 이미지(서비스) 앞의 Docker 자체 옵션일 때만 인정합니다. `--rm=true`는 `--rm`과 같게 보고, `--memory-swap 2g`처럼 값을 받는 옵션의 값은 이미지로 오인하지 않습니다.
- WSL에서는 `/mnt/<드라이브 문자>`가 분리 후 빈 디렉터리로 남은 경우도 감지합니다(다른 POSIX 마운트 경로는 이 감지 대상이 아닙니다).

경고가 나오면 이 절차를 적용하라는 뜻이므로 넘기지 않습니다.

## 4. Docker 용량 관리

### 용량이 커지는 원인

증분 빌드라도 용량이 크게 늘 수 있는 이유는 다음과 같습니다. 각 항목은 Docker 버전과 스토리지 드라이버에 따라 정도가 다릅니다.

- **레이어 캐시 무효화.** 어떤 단계의 입력이 바뀌면 그 단계와 이후 모든 단계의 캐시가 무효화되어 새 레이어가 만들어집니다. `COPY . .`을 의존성 설치보다 앞에 두면 소스 한 줄만 바꿔도 이후 설치 레이어가 매번 새로 생깁니다. 새 레이어는 해당 단계가 만든 파일 시스템 변경분을 담으므로, 의존성 설치처럼 변경분이 큰 단계가 반복되면 그만큼 쌓입니다.
- **참조되지 않는 이미지.** 같은 태그로 다시 빌드하면 이전 이미지는 태그를 잃고 다른 태그나 자식 이미지가 참조하지 않을 때 `<none>`(dangling) 이미지로 남을 수 있습니다. 레이어가 새 이미지와 겹치면 그 부분은 디스크를 추가로 쓰지 않지만, 달라진 레이어는 별도로 남습니다.
- **BuildKit 빌드 캐시.** 이미지와 별도로 단계별 결과와 `--mount=type=cache` 내용이 쌓입니다. 자동 정리 정책이 있어도 기본 한도가 크게 잡혀 있을 수 있어 `docker buildx du`로 확인합니다.
- **빌드 컨텍스트.** `.dockerignore`가 없으면 `build/`, `install/`, `log/`, bag 파일, `.git`까지 컨텍스트로 전송되고, `COPY`가 이를 포함하면 레이어와 캐시에 그대로 들어갑니다.
- **스토리지 드라이버 차이.** `overlay2`는 레이어별 디렉터리로 저장하고 같은 레이어는 공유합니다. 최근 Docker Desktop의 containerd 이미지 저장소는 스냅숏터 기반이라 사용량 표시가 다를 수 있습니다. `docker system df`는 공유 레이어 때문에 합계가 실제 점유와 다르게 보일 수 있으니 `docker system df -v`의 `SHARED SIZE`와 함께 판단합니다.
- **컨테이너 쓰기 레이어와 로그.** `--rm` 없이 반복 실행한 종료 컨테이너와 기본 `json-file` 로그(크기 제한이 없음)도 계속 늘어납니다.

먼저 읽기 전용 명령으로 현황을 확인합니다: `docker system df`, `docker system df -v`, `docker buildx du`, `docker images -f dangling=true`.

### 예방 습관

- 일회성 컨테이너는 `docker run --rm`으로 실행합니다. 이름을 붙여 유지하는 컨테이너는 서비스처럼 의도한 경우만 둡니다.
- `--no-cache`를 기본 해결책으로 쓰지 않습니다. 레이어 순서 문제나 매번 바뀌는 `ARG`, 타임스탬프 같은 실제 원인을 찾습니다.
- 빌드 컨텍스트마다 `.dockerignore`를 둡니다. 예: `build/`, `install/`, `log/`, `*.mcap`, `*.bag`, `.git`, 캐시, 대용량 데이터.
- Dockerfile은 변경이 적은 단계에서 많은 단계 순으로 배치하고, 의존성 목록만 먼저 복사해 설치한 뒤 소스를 복사합니다.
- 태그는 의도를 갖고 다시 씁니다. dangling 이미지와 오래된 BuildKit 캐시는 사용자가 승인한 주기로 정리합니다(`docker image prune`, `docker builder prune --filter until=168h` 또는 `--keep-storage <크기>`).
- 컨테이너 JSON 로그는 `--log-opt max-size=10m --log-opt max-file=3`으로 제한하거나 데몬의 `log-opts`에 같은 값을 설정합니다.
- 대규모 빌드 전후에는 `docker system df`와 `docker buildx du`를 함께 실행해 두 결과를 비교하고, 이미지, 빌드 캐시, 볼륨 각각의 실제 증가량을 확인합니다. 한쪽만 보면 BuildKit 캐시나 공유 레이어 때문에 증가량을 놓치기 쉽습니다.
- 컨테이너 출력은 컨테이너 레이어에 쓰지 않고 아래 "출력 저장: bind mount와 named volume"의 방식으로 `bulk_root/docker_outputs/<프로젝트>/`에 씁니다. `paths.docker_outputs`에 별도 절대 경로를 지정했다면 그 경로 아래 `<프로젝트>/`를 우선 사용합니다.

### 출력 저장: bind mount와 named volume

- **기본 named volume은 외장하드에 저장되지 않습니다.** `docker volume create`로 만든 볼륨은 Docker 내부 저장소(Windows Docker Desktop에서는 가상 디스크)에 놓이므로 C 드라이브 용량을 계속 사용합니다. 대용량 출력을 외장하드에 보내려면 확인된 외부 호스트 경로로의 **bind mount**를 씁니다.
- 외장하드가 분리된 상태에서 `-v <호스트 경로>:<컨테이너 경로>`를 쓰면 Docker가 없는 호스트 경로를 빈 디렉터리로 자동 생성할 수 있고, 그러면 출력이 조용히 시스템 드라이브에 쌓입니다. 이를 피하려고 `-v` 대신 `--mount`를 씁니다. `--mount type=bind`는 호스트 경로가 없으면 컨테이너를 시작하지 않고 오류를 냅니다.

  ```bash
  docker run --rm \
    --mount type=bind,source=/mnt/d/agent-bulk/docker_outputs/myproj,target=/out \
    myimage
  ```
  위 `source`는 `paths.docker_outputs`가 기본값(상대 경로)일 때의 예시입니다. 절대 경로를 지정했다면 `source`를 그 경로 아래 `<프로젝트>`로 바꿉니다.
- 실행 전에는 3절의 방법으로 `source` 경로(또는 그 부모)가 존재하고 쓸 수 있는지 먼저 확인합니다. `--mount`는 하위 폴더를 만들어 주지 않으므로 `bulk_root`(또는 절대 경로를 지정한 드라이브)가 연결된 것을 확인한 뒤 `docker_outputs/<프로젝트>`만 직접 만듭니다.
- Compose에서는 `volumes:`에 긴 문법(`type: bind`, `source`, `target`)을 쓰고, 호스트 경로 `source`가 없을 때 실패하도록 `bind: { create_host_path: false }`를 지정합니다.

`prune`, `rmi`, `volume rm`은 일괄 삭제입니다. 먼저 `docker system df` 결과를 보여 주고, 삭제 대상을 설명한 뒤 승인을 받습니다. 볼륨이 유일한 데이터 사본일 수 있으므로 `docker system prune -a --volumes`는 묻지 않고 실행하지 않습니다.

### Windows Docker Desktop (WSL2)

- Docker는 데이터를 가상 디스크(`docker_data.vhdx`, 구버전은 `ext4.vhdx`, Docker Desktop 데이터 폴더는 `%LOCALAPPDATA%` 아래)에 저장합니다. **이 파일은 기본적으로 자동으로 줄지 않는 경우가 많습니다.** prune으로 내부 공간을 비워도 디스크를 압축하기 전에는 `C:`의 여유 공간이 그대로일 수 있습니다. 일부 설정이나 버전에서 sparse VHD가 켜져 있을 때만 공간이 회수될 수 있으므로, 설치된 Docker Desktop과 WSL 설정을 확인하기 전에는 자동 회수를 가정하지 않습니다.
- 정리 후 공간을 돌려받으려면 Docker Desktop을 종료하고 `wsl --shutdown`을 실행한 다음 vhdx를 압축합니다(Hyper-V 도구의 `Optimize-VHD -Mode Full` 또는 `diskpart`의 `compact vdisk`). sparse VHD가 이미 적용된 환경이면 이 단계가 필요 없을 수 있으니 현재 상태를 먼저 확인합니다. 서비스 수준 변경이므로 사용자 승인이 먼저입니다.
- Docker 데이터 루트나 vhdx를 **탈착식 외장 드라이브로 옮겨서 용량 문제를 풀지 않습니다.** 엔진이 동작하는 중에 드라이브가 절전되거나 분리되면 데몬이 멈추고 이미지가 손상될 수 있습니다. 항상 연결된 내장 드라이브로 옮기는 것은 Docker Desktop의 디스크 이미지 위치 설정으로 가능하지만 이 역시 사용자 승인이 필요합니다.
- 권장 구조는 엔진과 이미지 저장소를 Docker 기본 위치에 두고(위 습관으로 크기를 억제), **출력 볼륨과 bind mount만 `bulk_root`로 지정**하는 것입니다.
- WSL에서 `/mnt/<drive>/...`로의 bind mount는 WSL 파일 시스템보다 느립니다. 입출력이 매우 많은 작업이라면 먼저 2절의 "처음부터 외부 저장소에 쓰기" 확인 절차를 거친 뒤에만 임시 로컬 기록을 선택합니다.

## 7. 계층형 에이전트 이력 보존과 대용량 캐시 회수

에이전트 학습·회고용 이력 보존과 시스템 드라이브 용량 보호를 동시에 달성하기 위해 데이터를 두 계층으로 분리합니다.

1. **장기 보존 계층 (6개월 이상, 경량·고가치)**:
   - Claude Code의 `cleanupPeriodDays`는 최소 180일 이상을 유지합니다(`sync.py`가 기존 더 긴 값을 줄이지 않고 비파괴 병합합니다).
   - `scripts/history_mine.py --write`와 `scripts/workflow_metrics.py`가 생성하는 **익명화·구조화 요약 리포트**는 `~/.agent-harness/reports/`에 로컬 보관합니다(원시 대화·인증정보는 절대 Git에 커밋하지 않습니다).
2. **주기적 회수 계층 (대용량·재생성 가능)**:
   - 방치된 `.worktree/`(채택·보류·폐기 상태 확인 후 정리), `~/.cache/uv`, `~/.codex/visualizations`, 오래된 Docker BuildKit 캐시와 로그 덤프는 주기적으로 용량을 점검해 사용자 승인 후 정리합니다.
   - 정리 후에도 Windows `C:` 여유 공간이 돌아오지 않으면 WSL `ext4.vhdx`와 `docker_data.vhdx` 크기를 점검하고 사용자 승인을 받아 압축합니다.
   - 활성 T3 스레드가 참조하는 worktree를 삭제하면 `t3_workspace_missing` 오류가 반복되므로, worktree 정리 전 해당 스레드의 완료·정착 여부를 먼저 확인합니다.
