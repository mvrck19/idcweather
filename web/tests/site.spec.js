const { test, expect } = require('@playwright/test');

const LONDON = { name: 'London', admin1: 'England', country: 'United Kingdom', latitude: 51.50853, longitude: -0.12574 };

const FORECAST = {
  current: { temperature_2m: 14.2, weather_code: 3, wind_speed_10m: 11.5, is_day: 1 },
  daily: {
    time: ['2026-10-01', '2026-10-02', '2026-10-03', '2026-10-04', '2026-10-05', '2026-10-06', '2026-10-07'],
    weather_code: [3, 61, 2, 0, 1, 80, 3],
    temperature_2m_max: [16.1, 14.8, 15.3, 17.9, 18.2, 15.0, 14.4],
    temperature_2m_min: [9.2, 10.1, 8.4, 7.9, 9.5, 10.3, 8.8],
    precipitation_sum: [0, 4.2, 0, 0, 0, 1.1, 0],
    wind_speed_10m_max: [18.4, 25.0, 12.1, 9.8, 11.0, 22.3, 15.6],
  },
};

const PARIS = { name: 'Paris', admin1: 'Île-de-France', country: 'France', latitude: 48.85341, longitude: 2.3488 };

// What the comparison API (weather_api.py) answers: results for each days ahead, from 0 to 7
const MODELS = [
  { id: 'ecmwf_ifs025', name: 'ECMWF IFS', also: [], temp: 0.31, rain: 1.4, wind: 1.9 },
  { id: 'icon_seamless', name: 'DWD ICON Global', also: ['ICON Europe (7km)'], temp: 0.58, rain: 0.9, wind: 1.38 },
  { id: 'gfs_seamless', name: 'NOAA GFS', also: [], temp: 0.79, rain: 1.1, wind: 2.12 },
];
const SAME_DAY = { temp: 'ecmwf_ifs025', rain: 'icon_seamless', wind: 'icon_seamless' };
const LATER = { temp: 'gfs_seamless', rain: 'icon_seamless', wind: 'icon_seamless' };
// The same-day winners for today, the `later` ones for every days ahead after that
const compared = ({ sameDay = SAME_DAY, later = LATER, models = MODELS, laterModels = models } = {}) => ({
  lat: 51.51, lon: -0.13, days: 7, start: '2026-11-16', end: '2026-11-22', referee: 'ERA5', units: {}, cached: false,
  by_days_ahead: Array.from({ length: 8 }, (_, ahead) => (
    { days_ahead: ahead, models: ahead ? laterModels : models, best: ahead ? later : sameDay })),
});

// Each model's own highs (and a tenth of it as daily rain), so tests can tell where a value came from
const MARK = { ecmwf_ifs025: 30, icon_seamless: 31, gfs_seamless: 32, icon_d2: 33 };

// Plain requests get the blended forecast. ?models=a,b,best_match gets them side by side, keys
// suffixed with the model ID (as Open-Meteo does); covered[model] limits the days a model forecasts.
function forecastFor(url, covered = {}) {
  const models = url.searchParams.get('models');
  if (!models) return FORECAST;
  const daily = { time: FORECAST.daily.time };
  for (const model of models.split(',')) {
    for (const [key, values] of Object.entries(FORECAST.daily)) {
      if (key === 'time') continue;
      const own = { temperature_2m_max: MARK[model], precipitation_sum: MARK[model] / 10 }[key];
      daily[`${key}_${model}`] = model === 'best_match' ? values
        : values.map((v, i) => (i >= (covered[model] ?? values.length) ? null : own ?? v));
    }
  }
  return { current: FORECAST.current, daily };
}

const isGeocoding = url => url.hostname === 'geocoding-api.open-meteo.com';
const isForecast = url => url.hostname === 'api.open-meteo.com';
const isRankingApi = url => url.port === '8000' && url.pathname === '/best-model';
const isSentryIngest = url => url.hostname.endsWith('.sentry.io');
const isSentryScript = url => url.pathname === '/sentry-11.1.0.min.js';

test.beforeEach(async ({ page }) => {
  // Never send test events to the real Sentry project
  await page.route(isSentryIngest, r => r.fulfill({ status: 200, body: '{}' }));
  // Ranking API unreachable unless a test says otherwise (later routes take precedence)
  await page.route(isRankingApi, r => r.abort());
});

async function expectLondonForecast(page) {
  await expect(page.locator('#place')).toHaveText('London');
  await expect(page.locator('#days li')).toHaveCount(7);
  await expect(page.locator('#forecast')).toBeVisible();
  await expect(page.locator('#intro')).toBeHidden();
  await expect(page.locator('#status')).toBeEmpty();
}

test.describe('with mocked Open-Meteo', () => {
  test.beforeEach(async ({ page }) => {
    await page.route(isGeocoding, r => r.fulfill({ json: { results: [LONDON] } }));
    await page.route(isForecast, r => r.fulfill({ json: forecastFor(new URL(r.request().url())) }));
  });

  test('picking a city from the results shows its forecast', async ({ page }) => {
    await page.goto('/');
    await page.locator('#q').fill('london');
    await page.locator('#results button', { hasText: 'London' }).click();

    await expectLondonForecast(page);
    await expect(page.locator('#region')).toHaveText('England, United Kingdom');
    await expect(page.locator('#now')).toHaveText('14° and overcast. Wind 12 km/h.');
    await expect(page).toHaveURL(/lat=51\.51&lon=-0\.13&/);  // rounded to ~1 km
  });

  test('Enter picks the top match', async ({ page }) => {
    await page.goto('/');
    await page.locator('#q').fill('london');
    await page.locator('#q').press('Enter');
    await expectLondonForecast(page);
  });

  test('a shared link opens straight to the forecast', async ({ page }) => {
    await page.goto('/?lat=51.5085&lon=-0.1257&name=London%2C+England%2C+United+Kingdom');
    await expectLondonForecast(page);
  });

  test('missing values in the forecast still render', async ({ page }) => {
    const gappy = structuredClone(FORECAST);
    gappy.daily.temperature_2m_min[2] = null;
    gappy.daily.precipitation_sum[1] = null;
    gappy.daily.wind_speed_10m_max[3] = null;
    gappy.daily.weather_code[4] = null;
    await page.route(isForecast, r => r.fulfill({ json: gappy }));

    await page.goto('/?lat=51.5085&lon=-0.1257&name=London');
    await expect(page.locator('#days li')).toHaveCount(7);
    await expect(page.locator('#days li').nth(2).locator('.lo')).toContainText('—');
    await expect(page.locator('#status')).toBeEmpty();
  });

  test('no matches tells you what to try', async ({ page }) => {
    await page.route(isGeocoding, r => r.fulfill({ json: {} }));  // Open-Meteo omits `results` when empty
    await page.goto('/');
    await page.locator('#q').fill('xqzv');
    await expect(page.locator('#results')).toContainText('No places match “xqzv”');
  });

  test('forecast service down shows a retry message', async ({ page }) => {
    await page.route(isForecast, r => r.abort());
    await page.goto('/?lat=51.5085&lon=-0.1257&name=London');
    await expect(page.locator('#status')).toHaveText("Couldn't load the forecast. Check your connection and try again.");
  });

  test('a failed forecast is reported to Sentry, without the visitor IP address or place', async ({ page }) => {
    await page.route(isForecast, r => r.abort());
    const sent = page.waitForRequest(req =>
      isSentryIngest(new URL(req.url())) && (req.postData() || '').includes('"step":"forecast"'));
    await page.goto('/?lat=51.51&lon=-0.13&name=London');
    const report = (await sent).postData();
    expect(report).toContain('"infer_ip":"never"');  // Sentry doesn't work out or keep the IP address
    expect(report).not.toContain('{{auto}}');
    expect(report).not.toMatch(/lat=|latitude|London/);  // nor the place, from any address
  });

  test('the site still works when Sentry is blocked', async ({ page }) => {
    await page.route(isSentryScript, r => r.abort());  // what an ad blocker does
    await page.route(isForecast, r => r.abort());
    await page.goto('/?lat=51.51&lon=-0.13&name=London');
    await expect(page.locator('#status')).toHaveText("Couldn't load the forecast. Check your connection and try again.");
  });

  test('makes no requests to Google (visitor IPs stay private)', async ({ page }) => {
    const hosts = new Set();
    page.on('request', req => hosts.add(new URL(req.url()).hostname));
    await page.goto('/?lat=51.51&lon=-0.13&name=London');
    await expectLondonForecast(page);
    expect([...hosts].filter(h => /google|gstatic/.test(h))).toEqual([]);
  });

  test('sets no cookies or browser storage', async ({ page, context }) => {
    await page.goto('/');
    await page.locator('#q').fill('london');
    await page.locator('#results button', { hasText: 'London' }).click();
    await expectLondonForecast(page);

    expect(await context.cookies()).toEqual([]);
    expect(await page.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0]);
  });
});

test.describe('switching to the most accurate models', () => {
  async function open(page, { covered = {}, apiDelay = 0, ...result } = {}) {
    await page.route(isForecast, r => r.fulfill({ json: forecastFor(new URL(r.request().url()), covered) }));
    await page.route(isRankingApi, async r => {
      await new Promise(done => setTimeout(done, apiDelay));
      await r.fulfill({ json: compared(result) });
    });
    await page.goto('/?lat=51.51&lon=-0.13&name=London');
  }

  test('a normal visit sends nothing to Sentry', async ({ page }) => {
    const sentry = [];
    page.on('request', req => {
      const url = new URL(req.url());
      if (isSentryScript(url) || isSentryIngest(url)) sentry.push(req.url());
    });
    await open(page);
    await expect(page.locator('#source')).toContainText('most accurate');
    expect(sentry).toEqual([]);
  });

  test('each day comes from the models most accurate that many days ahead', async ({ page }) => {
    await open(page);
    // Today's highs from ECMWF (best on the day), later days' from GFS (best further ahead)
    await expect(page.locator('#days .hi')).toHaveText([/30°/, ...Array(6).fill(/32°/)]);
    await expect(page.locator('#days .rain')).toHaveText(Array(7).fill('3.1 mm'));  // ICON's rain
    await expect(page.locator('#source')).toContainText(
      'Each day comes from the models that were most accurate that many days ahead');
    await expect(page.locator('#source')).toContainText(/judged against ERA5 weather records for 16\s*–\s*22 Nov\./);
  });

  test('shows which model each day comes from', async ({ page }) => {
    await open(page);
    await page.getByText('Which model for each day').click();
    const rows = page.locator('#picks tr');
    await expect(rows).toHaveCount(7);
    await expect(rows.nth(0)).toContainText('Today');
    await expect(rows.nth(0)).toContainText('the same day');
    await expect(rows.nth(0)).toContainText('ECMWF IFS');
    await expect(rows.nth(0)).toContainText('off by 0.31°');
    await expect(rows.nth(1)).toContainText('1 day ahead');
    await expect(rows.nth(1)).toContainText('NOAA GFS');
    await expect(rows.nth(6)).toContainText('6 days ahead');
    await expect(page.locator('#compare')).toContainText('compared with the ERA5 weather records');
  });

  test("every model's misses, for the days ahead picked in the menu", async ({ page }) => {
    await open(page, { laterModels: MODELS.slice(1) });
    await page.getByText('Which model for each day').click();
    const rows = page.locator('#ranking tr');
    await expect(rows).toHaveCount(3);  // the same day
    await expect(rows.nth(0).locator('.win')).toHaveText(['0.31°']);
    await expect(rows.nth(1).locator('.win')).toHaveText(['0.90 mm', '1.38 km/h']);
    await expect(rows.nth(1)).toContainText('same as ICON Europe (7km) here');

    await page.locator('#ahead').selectOption({ label: '3 days ahead' });
    await expect(rows).toHaveCount(2);
    await expect(rows.nth(0)).toContainText('DWD ICON Global');
  });

  test("the blend fills days a winner's forecast doesn't reach", async ({ page }) => {
    const iconD2 = { id: 'icon_d2', name: 'ICON D2 (2km)', also: [], temp: 0.2, rain: 2, wind: 3 };
    await open(page, { later: { ...LATER, temp: 'icon_d2' }, laterModels: [...MODELS, iconD2], covered: { icon_d2: 2 } });
    await expect(page.locator('#days .hi')).toHaveText([/30°/, /33°/, /15°/, /18°/, /18°/, /15°/, /14°/]);
    await expect(page.locator('#source')).toContainText(
      "Where a model's forecast doesn't reach that far, the blended forecast fills in.");
  });

  test('a tie takes that measure from the blend', async ({ page }) => {
    const models = MODELS.map(m => ({ ...m, rain: 1.0 }));
    await open(page, { sameDay: { ...SAME_DAY, rain: null }, later: { ...LATER, rain: null }, models });
    await expect(page.locator('#days .hi').first()).toContainText('30°');
    await expect(page.locator('#days .rain').nth(1)).toHaveText('4.2 mm');  // the blend's rain
    await page.getByText('Which model for each day').click();
    await expect(page.locator('#picks tr').first()).toContainText('Blend (tie)');
  });

  test('the forecast shows before the model comparison is ready', async ({ page }) => {
    await open(page, { apiDelay: 3000 });
    await expectLondonForecast(page);
    await expect(page.locator('#days .hi').first()).toContainText('16°');  // blended
    await expect(page.locator('#source')).toContainText('Checking which models');
    await expect(page.locator('#days .hi').first()).toContainText(`${MARK.ecmwf_ifs025}°`, { timeout: 6000 });
  });

  test('if the ranking API is down, the blended forecast stays', async ({ page }) => {
    await page.route(isForecast, r => r.fulfill({ json: forecastFor(new URL(r.request().url())) }));
    await page.goto('/?lat=51.51&lon=-0.13&name=London');  // API route aborts by default
    await expectLondonForecast(page);
    await expect(page.locator('#source')).toContainText("model comparison isn't available right now");
    await expect(page.locator('#days .hi').first()).toContainText('16°');
    await expect(page.locator('#compare')).toBeHidden();
  });

  test('a late comparison for the previous city is ignored', async ({ page }) => {
    await page.route(isGeocoding, r => {
      const london = new URL(r.request().url()).searchParams.get('name') === 'london';
      return r.fulfill({ json: { results: [london ? LONDON : PARIS] } });
    });
    await page.route(isForecast, r => r.fulfill({ json: forecastFor(new URL(r.request().url())) }));
    await page.route(isRankingApi, async r => {
      const isLondon = new URL(r.request().url()).searchParams.get('lat') === '51.51';
      if (isLondon) await new Promise(done => setTimeout(done, 1500));  // London's answer arrives late
      const allIcon = { temp: 'icon_seamless', rain: 'icon_seamless', wind: 'icon_seamless' };
      await r.fulfill({ json: isLondon ? compared() : compared({ sameDay: allIcon, later: allIcon }) });
    });

    await page.goto('/');
    await page.locator('#q').fill('london');
    await page.locator('#results button', { hasText: 'London' }).click();
    await page.locator('#q').fill('paris');
    await page.locator('#results button', { hasText: 'Paris' }).click();
    await expect(page.locator('#days .hi')).toHaveText(Array(7).fill(/31°/));  // ICON's highs, Paris's answer

    await page.waitForTimeout(2000);  // London's late answer has now arrived
    await expect(page.locator('#place')).toHaveText('Paris');
    await expect(page.locator('#days .hi')).toHaveText(Array(7).fill(/31°/));
  });
});

// Real API: catches Open-Meteo changing its response shape. Skip offline with --grep-invert @live
test('live: London forecast loads from the real API @live', async ({ page }) => {
  await page.goto('/');
  await page.locator('#q').fill('london');
  await page.locator('#results button', { hasText: 'England' }).click();
  await expect(page.locator('#days li')).toHaveCount(7, { timeout: 15000 });
  await expectLondonForecast(page);
});
