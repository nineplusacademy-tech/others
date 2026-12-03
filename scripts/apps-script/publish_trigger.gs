/**
 * 정시 발행 알람 — GitHub Actions의 'Run workflow'를 정해진 시각에 대신 누른다. (2026-12-03)
 *
 * GitHub 자체 예약은 몇 시간씩 늦지만, 수동 실행(workflow_dispatch)은 바로 시작한다.
 * 설정 순서는 docs/publishing-plan.md 2-1-1 참고.
 *
 * 토큰은 이 코드에 적지 않는다. Apps Script의 [프로젝트 설정 > 스크립트 속성]에
 * GITHUB_TOKEN 이라는 이름으로만 넣는다(이 저장소 한 곳, Actions: Read and write).
 */
var REPO = 'nineplusacademy-tech/others';
var BRANCH = 'claude/academy-marketing-automation-lquj1w';
var TIMEZONE = 'Asia/Seoul';

// 같은 대기열(concurrency group)에는 '실행 중 1개 + 대기 1개'만 남는다.
// 한꺼번에 보내면 대기 중이던 실행이 취소되므로 사이를 띄운다.
var GAP_MS = 150 * 1000;

// [함수 이름, 요일, 시(한국 시각)] — 실제 실행은 ±15분 정도 차이가 날 수 있다.
var SCHEDULE = [
  ['mondayPublish', 'MONDAY', 10],
  ['mondayFollowUp', 'MONDAY', 14],
  ['tuesdayCardnews', 'TUESDAY', 10],
  ['thursdayShorts', 'THURSDAY', 10]
];

/** 월 10시: 교육뉴스 + 메인블로그(구글 블로그). */
function mondayPublish() {
  runAll([
    ['publish-edu.yml', {}],
    ['publish.yml', { phase: 'blog' }]
  ]);
}

/** 월 14시: 네이버 주소를 기록한 뒤 올라가는 스레드·페이스북 글. 올릴 게 없으면 아무 일도 안 한다. */
function mondayFollowUp() {
  runAll([
    ['publish-edu-thread.yml', {}],
    ['publish-thread.yml', {}],
    ['publish-fb-post.yml', {}]
  ]);
}

/** 화 10시: 카드뉴스. */
function tuesdayCardnews() {
  runAll([['publish.yml', { phase: 'cardnews' }]]);
}

/** 목 10시: 릴스·유튜브 쇼츠. */
function thursdayShorts() {
  runAll([['publish.yml', { phase: 'social' }]]);
}

/** 설정 확인용: 아무것도 게시하지 않는 시험 실행(dry_run). */
function testConnection() {
  dispatch('publish.yml', { phase: 'all', dry_run: 'true' });
  Logger.log('성공: GitHub Actions 탭에서 시험 실행(dry_run)을 확인하세요.');
}

/** 처음 한 번 실행: 위 시간표대로 알람을 만든다. 다시 실행해도 중복되지 않는다. */
function setupTriggers() {
  var names = SCHEDULE.map(function (row) { return row[0]; });
  ScriptApp.getProjectTriggers().forEach(function (trigger) {
    if (names.indexOf(trigger.getHandlerFunction()) !== -1) ScriptApp.deleteTrigger(trigger);
  });
  SCHEDULE.forEach(function (row) {
    ScriptApp.newTrigger(row[0])
      .timeBased()
      .onWeekDay(ScriptApp.WeekDay[row[1]])
      .atHour(row[2])
      .nearMinute(0)
      .inTimezone(TIMEZONE)
      .create();
  });
  Logger.log('알람 ' + SCHEDULE.length + '개를 만들었습니다.');
}

/** 여러 워크플로를 차례로 실행한다. 하나가 실패해도 나머지는 계속하고, 끝에 알린다. */
function runAll(jobs) {
  var errors = [];
  jobs.forEach(function (job, index) {
    if (index > 0) Utilities.sleep(GAP_MS);
    try {
      dispatch(job[0], job[1]);
    } catch (error) {
      errors.push(job[0] + ': ' + error.message);
    }
  });
  // 예외를 던지면 Apps Script가 실패 알림 메일을 보낸다.
  if (errors.length) throw new Error('발행 실행 요청 실패 — ' + errors.join(' / '));
}

/** 워크플로 하나의 'Run workflow'를 누른다. 일시 오류는 두 번 더 시도한다. */
function dispatch(workflow, inputs) {
  var token = PropertiesService.getScriptProperties().getProperty('GITHUB_TOKEN');
  if (!token) throw new Error('스크립트 속성에 GITHUB_TOKEN이 없습니다.');

  var url = 'https://api.github.com/repos/' + REPO + '/actions/workflows/' + workflow + '/dispatches';
  var options = {
    method: 'post',
    contentType: 'application/json',
    headers: {
      Authorization: 'Bearer ' + token,
      Accept: 'application/vnd.github+json',
      'X-GitHub-Api-Version': '2022-11-28'
    },
    payload: JSON.stringify({ ref: BRANCH, inputs: inputs }),
    muteHttpExceptions: true
  };

  var lastError = '';
  for (var attempt = 1; attempt <= 3; attempt++) {
    var code = 0;
    try {
      var response = UrlFetchApp.fetch(url, options);
      code = response.getResponseCode();
      if (code === 204 || code === 200) {
        Logger.log('실행 요청 완료: ' + workflow + ' ' + JSON.stringify(inputs));
        return;
      }
      lastError = 'HTTP ' + code + ' ' + response.getContentText().slice(0, 200);
    } catch (error) {
      lastError = error.message;
    }
    // 토큰 만료·권한·이름 오류(4xx)는 다시 해도 같으므로 바로 알린다.
    if (code >= 400 && code < 500) break;
    if (attempt < 3) Utilities.sleep(20 * 1000);
  }
  throw new Error(lastError);
}
