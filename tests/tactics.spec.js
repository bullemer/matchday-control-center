const {test, expect} = require('@playwright/test');

const sample = {mode:'pitch', pitch:{length:105,width:68}, sources:['cam1','cam2'],
  players:[{id:7,team:'home',xy:[-10,15]}], ball:{xy:[0,0]}, owner:'home',
  kits:{home:'#ff0000',away:'#0000ff'}, shape:{home:{lines:[2,1],width:18,length:24}},
  control:Array(160).fill('home'), offset:1};
const totals = {frames:2, ball_frames:1, mean_visible:{home:3,away:2,unknown:1}, seconds:{home:2,away:1,unknown:1}, heat:{home:Array(160).fill(1),away:Array(160).fill(0)}};

test('Live tactics handles tracking views, live pitch layers and stale graphics', async ({page}) => {
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  let config = {enabled:false,graphic:false,home:'#ff0000',away:'#0000ff',source:'cam1'};
  let lost = false;
  await page.route('**/api/tactics', async route => {
    if (route.request().method()==='POST') {
      config = {...config, ...route.request().postDataJSON()};
      if (!config.enabled) config.graphic = false;
    }
    const row = config.source === 'aligned' ? sample : {...sample,mode:'image',sources:['cam1'],
      players:[{id:3,uv:[.3,.5],team:null}], ball:null,shape:{}};
    await route.fulfill({json:{ok:true,cameras:['cam1','cam2'],config,totals,showing:config.graphic && !lost,
      sample:config.enabled && !lost ? row : null,note:lost?'Waiting for cam1':''}});
  });
  await page.goto('/');
  await page.locator('[data-tab-btn="director"]').click();
  const start = page.locator('#tactics-start'), graphic = page.locator('#tactics-graphic');
  const name = await page.evaluate(() => {
    const cam = state.cameraList.find(c => c.id === 'cam1');
    return cam.label;
  });
  await expect(page.locator('#tactics-source option').first()).toHaveText(name);
  await start.click();
  await expect(page.locator('#tactics')).toContainText(name + ' · Image positions');
  await expect(graphic).toBeDisabled();
  await expect(page.locator('#tactics')).toContainText('Ball observed in 50%');
  await start.click();
  await page.locator('#tactics-source').selectOption('aligned');
  await start.click();
  await expect(page.locator('#tactics')).toContainText('Home 67%');
  await page.locator('#tactics [data-layer]').selectOption('home');
  await graphic.check();
  await expect(page.locator('#tactics-air')).toContainText('ACTIVE');
  lost=true;
  await expect(page.locator('#tactics canvas')).toBeHidden();
  await expect(page.locator('#tactics-note')).toHaveText('Waiting for ' + name);
  await expect(page.locator('#tactics-air')).toContainText('waiting');
  await graphic.uncheck();
  await start.click();
  await expect(start).toHaveText('Start analysis');
  expect(errors).toEqual([]);
});

test('Review recording, move timeline and select tactical layer on mobile', async ({page}) => {
  await page.setViewportSize({width:390,height:844});
  await page.route('**/api/recordings', async route => {
    const response = await route.fetch();
    const json = await response.json();
    json.recordings[0].tactics = true;
    json.recordings[0].file = 'fixture.mp4';
    await route.fulfill({response,json});
  });
  await page.route('**/api/recordings/*/tactics', route => route.fulfill({json:{ok:true,totals,
    samples:[{...sample,coverage:{until:2}},{...sample,offset:65,coverage:{until:66}}]}}));
  await page.goto('/');
  await page.getByRole('tab',{name:/Recordings/}).click();
  await page.getByRole('button',{name:'Review tactics'}).click();
  const dialog = page.locator('#tactics-review');
  await dialog.locator('input').press('End');
  await expect(dialog).toContainText('1:05');
  await dialog.locator('select').selectOption('control');
  await expect(dialog.locator('canvas')).toBeVisible();
  await expect(dialog.locator('a')).toHaveCount(2);
  expect(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  const simulateTime = t => dialog.locator('video').evaluate((video, time) => {
    Object.defineProperty(video, 'currentTime', {configurable:true,value:time});
    Object.defineProperty(video, 'seeking', {configurable:true,value:false});
    video.dispatchEvent(new Event('timeupdate'));
  }, t);
  await simulateTime(0);
  await expect(dialog.locator('canvas')).toBeHidden();
  await simulateTime(1);
  await expect(dialog.locator('canvas')).toBeVisible();
  await simulateTime(50);
  await expect(dialog).toContainText('No analysis');
  await simulateTime(65);
  await expect(dialog.locator('canvas')).toBeVisible();
  await dialog.getByText('Close').click();
  await expect(dialog).toBeHidden();
});
