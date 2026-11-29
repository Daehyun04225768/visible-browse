# 변경 이력

## 1.3.1 (2026-11-29)
- **README.md 복구**: 1.3.0에서 README를 install.py 생성본으로 바꾸면서 저장소에 `README.md`가 없어져 GitHub에 소개 글이 표시되지 않았음. `README.md`를 저장소에 포함하는 고정 문서로 되돌림(명령은 `python`, macOS·Linux는 `python3`로 안내). `README.template.md` 삭제, install.py는 `SKILL.md`만 생성
- 1.3.0 항목 정정: install.py는 이전 치환값을 되돌려 치환하지 않고 매번 템플릿에서 새로 생성함(역치환은 `python`→`python3` 같은 문자열을 망가뜨릴 수 있어 제거). `.skill_dir`·`.skill_python`은 기록용이며 로직에는 쓰지 않음. 생성본은 `SKILL.md`뿐이며 `.gitignore`로 제외

## 1.3.0 (2026-11-29)
macOS (Apple Silicon, macOS 26.7.1) 실기 검증 완료. Windows 동작은 그대로 유지(sys.platform 분기).

- **문서 템플릿 OS 중립화**: SKILL.template.md·README.template.md를 원본으로 두고, `<SKILL_DIR>`·`<PYTHON>` 자리표시자를 install.py가 OS별 실제 값(`python`/`python3`, 절대 경로, 슬래시 경로)으로 치환해 SKILL.md/README.md를 생성. 생성본은 `.gitignore`로 커밋 제외.
- **install.py 개선**: 이전 치환값(`<SKILL_DIR>`, `<PYTHON>`)도 되돌려 갱신 가능(`.skill_dir`, `.skill_python` 기록). 멱등 실행 보장. 폴더 이동 후 재실행 시 새 경로·명령으로 갱신.
- **README 지원 환경 표 갱신**: macOS를 "Apple Silicon에서 검증됨"으로, Intel Mac·다중 모니터·권한 팝업 없이 첫 실행 흐름은 "미검증"으로 명시. Linux는 "코드 경로 추가됨, 미검증" 유지.
- **검증된 macOS 동작 항목 (실행 출력으로 확인됨)**:
  - Chrome 자동 탐색(`/Applications/Google Chrome.app`, `~/Applications/Google Chrome.app`, `CHROME_PATH` 환경변수) — `--doctor` 출력에서 경로 확인
  - 전용 프로필 디렉터리 생성·재사용(`~/chrome-visible-profile`) — `--doctor`에서 프로필 경로·존재 여부 확인
  - Chrome 디버그 포트 자동 할당(`--remote-debugging-port=0`) 및 `DevToolsActivePort` 파일 기반 연결 — `--doctor`에서 포트·ws 경로 출력
  - 기존 Chrome 프로세스 재사용(포트·ws 경로 일치 확인 후 CDP 연결) — 두 번째 실행 시 `--doctor` 포트(51252)와 ws 경로가 동일함 확인
  - 프로세스 그룹 종료(`killpg`/`pkill -f`)로 깨끗한 재시작 — 코드 경로 존재, 실기에서 Chrome 종료 후 재실행 시 새 포트 할당으로 간접 확인
  - `osascript`로 Chrome 창 맨 앞으로 가져오기(자동화 권한 1회 허용 후 동작) — 검색 실행 시 창이 전면으로 옴 확인
  - `--use-mock-keychain` 플래그로 키체인 프롬프트 억제 — 실행 중 키체인 팝업 발생하지 않음 관찰
  - Google 검색 → 결과 스크롤 → 상위 사이트 방문 → 본문/표 수집 → 마크다운 저장 전체 플로우 — `20261129_화면검색_*.md` 생성으로 확인
  - `visit_urls.py` 직접 URL 방문 수집 — `20261129_verify.md` 생성으로 확인
  - `--doctor` 환경·포트·연결 상대 점검 출력 정상 — 매 실행 시 포트·ws 경로·브라우저 버전 출력
- **확인하지 못한 항목(미검증·제한)**:
  - Intel Mac (Apple Silicon만 테스트)
  - macOS에서 자동화 권한 사전 허용 없이 최초 실행 시 권한 팝업 처리 흐름(수동 허용 필요)
  - 다중 모니터 환경에서 `osascript` 창 포커스
  - Linux 전체(코드 경로만 있음, 실기 미확인)
  - Windows에서 macOS 변경 사항 부작용 여부(별도 PC 미테스트)
- **알려진 이슈**: 첫 검색 실행 시 구글 캡차(비정상 트래픽 안내)가 1회 발생해 Chrome 재시작 후 재시도함(스크립트 내 재시도 로직으로 자동 복구). 이후 실행은 캡차 없음.
- **버전 파일**: `VERSION` 1.3.0으로 갱신

## 1.2.1 (2026-11-29)
- SKILL.md: `⚠ 대상 불일치` 사이트의 값은 표·본문·결론에 적지 않고 "해당 없음(지역 불일치)" 한 줄로만 남기는 규칙 추가. 계기: 1.2.0 테스트에서 모델이 경고를 읽고도 서울 값을 "대구 아님" 표시와 함께 날짜별 표에 적었고, 날짜 열도 하루 밀려 옮김

## 1.2.0 (2026-11-29)
- 수집 스크립트가 본문 앞부분의 '선택된 지역' 줄(예: "서울특별시 동작구 신대방제2동")을 감지해 md에 `- 대상 확인:` 줄로 기록. 검색어의 지역(서울·대구 등 시·도)과 다르면 `⚠ 대상 불일치`를 사이트 항목과 `날짜 검증 요약`에 표시하고 실행 중에도 출력
- `visit_urls.py`: 선택 지역이 감지되면 md에 표시
- 한계: 한국 시·도 + 시군구 형태의 단독 줄만 감지(다른 나라·다른 표기·메뉴 속 지역은 감지 못 함). 지역 외 기본 선택값(매장·통화 등)은 SKILL.md 규칙으로만 점검
- 계기: 1.1.2 실사용 테스트에서 기상청 대구·경북 URL이 본문상 "서울 동작구" 기준이었는데 모델이 규칙을 건너뛰고 대구 예보로 답함. 모델 규칙만으로는 부족해 스크립트에서 표시하도록 변경

## 1.1.2 (2026-11-29)
- SKILL.md: 페이지에 선택된 대상(지역·매장·통화·언어·모델 등)이 질문과 같은지 본문에서 확인하는 규칙 추가. 다르면 "대상 불일치"로 적고 값을 쓰지 않음. 점검표 ④에도 반영. 계기: 1.1.1 실사용 테스트에서 기상청 대구·경북 URL의 표가 본문상 "서울 동작구" 기준인데 대구 예보로 답함

## 1.1.1 (2026-11-29)
- SKILL.md: 요청한 날짜·항목의 값이 수집되지 않았을 때 기후 평균·월간 개요로 날짜별 수치(기온 범위, 강수확률 등)를 만들어 내지 않는 규칙 추가. 최종 답변 점검표 ③에도 반영. 계기: 1.1.0 실사용 테스트(대구 날씨)에서 평균값으로 11/30·12/1 예상 기온·강수확률 표를 작성함

## 1.1.0 (2026-11-29)
다른 Windows PC 테스트에서 발견된 문제 수정과 macOS·Linux 코드 경로 추가.

- **포트 충돌 수정(핵심)**: 9222 고정을 없애고 `--remote-debugging-port=0`으로 띄운 뒤 `DevToolsActivePort`(1행 포트, 2행 ws 경로)로 연결. 재사용할 때도 `/json/version`의 `webSocketDebuggerUrl` 경로가 파일과 같을 때만 내 Chrome으로 인정. 사례: D5 Launcher(내장 Chrome)가 `127.0.0.1:9222`를 먼저 점유해 우리 Chrome은 `[::1]:9222`에만 열렸고, 스크립트가 D5에 연결해 화면의 Chrome이 `about:blank`에서 멈춤
- `--port N` / `VISIBLE_BROWSE_CDP_PORT`: 고정 포트 지원. 다른 프로세스가 쓰면 이름·PID를 알리고 종료
- `--doctor`: 환경·포트 점유·연결 상대 점검
- `install.py`: `SKILL.md`·`README.md`의 `<SKILL_DIR>`를 실제 경로로 자동 치환
- `SKILL.md` 맨 앞에 YAML frontmatter 추가
- Chrome 찾기: `CHROME_PATH` → Windows 환경변수(PROGRAMFILES 등) → macOS `.app` → Linux `which`
- macOS·Linux(미검증): 프로세스 그룹 기록·종료, `osascript`/`wmctrl` 창 올리기, `--use-mock-keychain`, `--password-store=basic`, root·컨테이너 `--no-sandbox`
- 구글 결과 대기 40초 + 대체 선택자, 실패 시 현재 URL·제목 출력
- README: 문제 해결 절 추가, 지원 환경 갱신
- 확인하지 못한 항목: 개발 PC 밖의 macOS·Linux 실행, 원래 문제가 났던 PC에서의 재현 확인

## 1.0.0 (2026-11-28)
최초 버전. Windows 11 + Chrome 기준.

- 눈에 보이는 Chrome으로 구글 검색, 상위 사이트 방문, 본문·표 수집, md 저장
- 연도 자동 보정과 날짜 검증(오래된 자료 건너뜀)
- 로그인·구독 페이지 안내 막대와 대기, 건너뛰기
- Chrome 크래시·흰 화면 복구, 차단 사이트 뒤 연쇄 이동 실패 방지
- SKILL.md: 범용 규칙과 시세·금융 부록
- 라이선스: MIT
- 알려진 한계: 텍스트만 수집(이미지·PDF·동영상 불가), macOS·Linux 미지원(미검증)

다음 계획: 1.1.0에서 macOS·Linux 대응(Chrome 경로, 강제 종료, 창 올리기, 문서 경로).
