# 변경 이력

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
