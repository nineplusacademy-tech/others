/**
 * 2027 정시 발행 알람 (2026-12-22 수정안, 적용은 12/31 원장님이 직접). 올해 파일(publish_trigger.gs)은 그대로 둔다.
 *
 * 게시는 모두 한국 시간 13:00 기준. 월·토만 네이버 주소를 기록한 뒤 올라가는 후속 알람(13:30)이 하나씩 더 있다.
 * 같은 대기열(concurrency group)에는 '실행 중 1개 + 대기 1개'만 남으므로 한 알람 안의 여러 실행은 GAP_MS 간격을 둔다.
 *
 * 바꾸는 방법(12/31): script.google.com의 기존 프로젝트에서 이 파일 내용으로 코드를 교체해 저장 → setupTriggers 실행.
 * setupTriggers는 올해 알람 4개(LEGACY_HANDLERS)와 2027 알람을 모두 지우고 새로 만든다. 트리거 목록이 9개인지 확인한다.
 * 되돌리려면 publish_trigger.gs(올해 파일)로 교체하고 다시 setupTriggers를 실행한다.
 * 토큰은 이 코드에 적지 않는다(스크립트 속성 GITHUB_TOKEN, 이름 nineplus-publish-alarm, 만료 2027-12-03).
 */
var REPO = 'nineplusacademy-tech/others';
var BRANCH = 'claude/academy-marketing-automation-lquj1w';
var TIMEZONE = 'Asia/Seoul';
var GAP_MS = 150 * 1000;

// 올해 알람의 함수 이름 — 교체 때 이 이름의 트리거가 남아 있으면 지운다.
var LEGACY_HANDLERS = ['mondayPublish', 'mondayFollowUp', 'tuesdayCardnews', 'thursdayShorts'];

// [함수 이름, 요일, 시, 분(한국 시각)] — 실제 실행은 ±15분 정도 차이가 날 수 있다.
var SCHEDULE = [
  ['monBlog', 'MONDAY', 13, 0],
  ['monFollowUp', 'MONDAY', 13, 30],
  ['tueCardnews', 'TUESDAY', 13, 0],
  ['wedReel1', 'WEDNESDAY', 13, 0],
  ['thuPhoto', 'THURSDAY', 13, 0],
  ['friReel2', 'FRIDAY', 13, 0],
  ['satEdu', 'SATURDAY', 13, 0],
  ['satFollowUp', 'SATURDAY', 13, 30],
  ['sunMood', 'SUNDAY', 13, 0]
];

/** 월 13시: 학원홍보글(구글 블로그, 네이버 주소가 있으면 스레드 요약). */
function monBlog() {
  runAll([['publish.yml', { phase: 'blog' }]]);
}

/** 월 13:30: 네이버 주소가 기록된 뒤 올라가는 스레드·페이스북 소개글. 올릴 게 없으면 아무 일도 안 한다. */
function monFollowUp() {
  runAll([
    ['publish-thread.yml', {}],
    ['publish-fb-post.yml', {}]
  ]);
}

/** 화 13시: 캐러셀①(인스타·페이스북·스토리) + 스레드 감성 글. */
function tueCardnews() {
  runAll([
    ['publish.yml', { phase: 'cardnews' }],
    ['publish-mood.yml', {}]
  ]);
}

/** 수 13시: 숏폼① 웹툰형(릴스·유튜브 쇼츠·페이스북 릴스). */
function wedReel1() {
  runAll([['publish.yml', { phase: 'reel1' }]]);
}

/** 목 13시: 학원 사진 인스타 스토리 + 스레드 감성 글. */
function thuPhoto() {
  runAll([
    ['publish.yml', { phase: 'photo' }],
    ['publish-mood.yml', {}]
  ]);
}

/** 금 13시: 숏폼② AI 실사. */
function friReel2() {
  runAll([['publish.yml', { phase: 'reel2' }]]);
}

/** 토 13시: 교육뉴스 구글 블로그. */
function satEdu() {
  runAll([['publish-edu.yml', {}]]);
}

/** 토 13:30: 교육뉴스 스레드 요약·페이스북 소개글·캐러셀(인스타·페이스북). 네이버 글이 공개 전이면 미뤄진다. */
function satFollowUp() {
  runAll([
    ['publish-edu-thread.yml', {}],
    ['publish-fb-post.yml', {}]
  ]);
}

/** 일 13시: 스레드 감성 글. */
function sunMood() {
  runAll([['publish-mood.yml', {}]]);
}

/** 설정 확인용: 아무것도 게시하지 않는 시험 실행(dry_run). */
function testConnection() {
  dispatch('publish.yml', { phase: 'all', dry_run: 'true' });
  Logger.log('성공: GitHub Actions 탭에서 시험 실행(dry_run)을 확인하세요.');
}

/** 12/31에 한 번 실행: 올해·2027 알람을 모두 지우고 위 시간표대로 새로 만든다. 다시 실행해도 중복되지 않는다. */
function setupTriggers() {
  var names = SCHEDULE.map(function (row) { return row[0]; }).concat(LEGACY_HANDLERS);
  ScriptApp.getProjectTriggers().forEach(function (trigger) {
    if (names.indexOf(trigger.getHandlerFunction()) !== -1) ScriptApp.deleteTrigger(trigger);
  });
  SCHEDULE.forEach(function (row) {
    ScriptApp.newTrigger(row[0])
      .timeBased()
      .onWeekDay(ScriptApp.WeekDay[row[1]])
      .atHour(row[2])
      .nearMinute(row[3])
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
