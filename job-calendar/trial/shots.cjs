const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch(), out = [];
  for (const [n, w, h] of [['PC', 1280, 900], ['폰', 390, 844]]) {
    const p = await b.newPage({ viewport: { width: w, height: h }, timezoneId: 'Asia/Seoul', locale: 'ko-KR' });
    p.on('pageerror', (e) => out.push(n + ' 오류 ' + e));
    await p.goto('http://localhost:8123/jobs/');
    await p.waitForSelector('#meta b');
    const m = () => p.textContent('#meta');
    out.push(n + ' 처음: ' + (await m()));
    await p.click('#energyOnly');
    out.push(n + ' 에너지: ' + (await m()) + ' / 개발만=' + (await p.getAttribute('#techOnly', 'aria-pressed')) + ' 달력 칸=' + (await p.locator('.day em').count()));
    await p.screenshot({ path: `trial/${n}-에너지-달력.png` });
    await p.click('#view button[data-v=list]');
    out.push(n + ' 에너지 목록 카드: ' + (await p.locator('#dayList .post').count()));
    await p.screenshot({ path: `trial/${n}-에너지-목록.png` });
    await p.click('#techOnly');
    out.push(n + ' 에너지+데이터·IT 카드: ' + (await p.locator('#dayList .post').count()));
    await p.click('#reset');
    await p.click('#view button[data-v=past]');
    await p.waitForSelector('#dayList .post');
    out.push(n + ' 지난 공고: ' + (await m()) + ' 카드 ' + (await p.locator('#dayList .post').count()));
    await p.screenshot({ path: `trial/${n}-지난-공고.png` });
    await p.click('#morePast');
    out.push(n + ' 더 보기 뒤 카드 ' + (await p.locator('#dayList .post').count()));
    await p.click('#view button[data-v=cal]');
    out.push(n + ' 달력 복귀 칸 ' + (await p.locator('.day').count()) + ' 가로 넘침 ' + (await p.evaluate(() => document.documentElement.scrollWidth > innerWidth)));
  }
  await b.close();
  require('fs').writeFileSync('trial/ui.txt', out.join('\n'));
})();
