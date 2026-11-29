// Error reporting. Sentry's script (error reports only; a copy of browser.sentry-cdn.com/11.1.0/bundle.min.js
// served from this site) loads only once something has gone wrong, so a normal visit sends nothing to
// Sentry. Reports leave out the visitor's IP address, cookies, browser headers and the page's address
// (it holds the place). Errors from before the script arrives wait in `unsent`; if an ad blocker stops
// it, they're simply dropped.
const isLocal = ['localhost', '127.0.0.1'].includes(location.hostname);
let sentry = 'not loaded';  // then 'loading', then 'ready'
const unsent = [];

function report(err, step) {
  if (sentry === 'ready') {
    Sentry.captureException(err, { tags: { step } });
    return;
  }
  unsent.push([err, step]);
  if (sentry === 'not loaded') loadSentry();
}

function loadSentry() {
  sentry = 'loading';
  document.head.append(Object.assign(document.createElement('script'), {
    src: 'sentry-11.1.0.min.js',
    integrity: 'sha384-7jVVfAvaX3y852Rk6WDz/q+lduPMR5XC9J+uN/EqtsaGfvOiHiMtNQuv+kkrguU7',
    onload() {
      Sentry.init({
        dsn: 'https://dbb08a295a5c0eaedaf0122102d72c08@o4512168525037568.ingest.de.sentry.io/4512179761840208',
        environment: isLocal ? 'development' : 'production',
        // Sentry's own default is to collect all of these; userInfo also covers the IP address
        dataCollection: { userInfo: false, cookies: false, httpHeaders: false, urlQueryParams: false },
        // No visit-counting sessions: only the error itself is sent
        integrations: defaults => defaults.filter(integration => integration.name !== 'BrowserSession'),
        maxBreadcrumbs: 0,  // the trail of earlier requests would carry the place's coordinates
        beforeSend(event) {  // the page's address without the place (Sentry keeps it despite urlQueryParams)
          if (event.request?.url) event.request.url = location.origin + location.pathname;
          return event;
        },
      });
      sentry = 'ready';
      unsent.splice(0).forEach(([err, step]) => report(err, step));
    },
  }));
}

// The model-comparison API (weather_api.py): its own uvicorn locally, the same address when hosted
const API_URL = isLocal ? 'http://127.0.0.1:8000' : '';

// WMO weather codes, same mapping as the CLI
const CODES = {
  0: ['☀️', 'Clear sky'], 1: ['🌤️', 'Mainly clear'], 2: ['⛅', 'Partly cloudy'], 3: ['☁️', 'Overcast'],
  45: ['🌫️', 'Foggy'], 48: ['🌫️', 'Rime fog'],
  51: ['💧', 'Light drizzle'], 53: ['💧', 'Moderate drizzle'], 55: ['💧', 'Dense drizzle'],
  61: ['🌧️', 'Slight rain'], 63: ['🌧️', 'Moderate rain'], 65: ['🌧️', 'Heavy rain'],
  71: ['❄️', 'Slight snow'], 73: ['❄️', 'Moderate snow'], 75: ['❄️', 'Heavy snow'], 77: ['🌨️', 'Snow grains'],
  80: ['🌦️', 'Slight showers'], 81: ['🌦️', 'Moderate showers'], 82: ['⛈️', 'Violent showers'],
  85: ['🌨️', 'Slight snow showers'], 86: ['🌨️', 'Heavy snow showers'],
  95: ['⛈️', 'Thunderstorm'], 96: ['⛈️', 'Thunderstorm with hail'], 99: ['⛈️', 'Thunderstorm with heavy hail'],
};

const $ = id => document.getElementById(id);
const q = $('q'), results = $('results');
const setStatus = text => { $('status').textContent = text; };

async function getJSON(url, params) {
  const res = await fetch(`${url}?${new URLSearchParams(params)}`);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

function describe(code, isDay = 1) {
  const [icon, text] = CODES[code] || ['❓', 'Unknown'];
  return [!isDay && code <= 1 ? '🌙' : icon, text];
}

const deg = v => (v == null ? '—' : `${Math.round(v)}°`);

// --- Search -------------------------------------------------------------

let searchTimer, searchSeq = 0;

q.addEventListener('input', () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(search, 250);
});
q.addEventListener('keydown', e => {
  if (e.key === 'Escape') results.hidden = true;
});
$('search').addEventListener('submit', e => {
  e.preventDefault();
  clearTimeout(searchTimer);
  search(true);  // Enter picks the top match
});

async function search(pickFirst = false) {
  const name = q.value.trim();
  const seq = ++searchSeq;
  if (name.length < 2) { results.hidden = true; return; }

  try {
    const data = await getJSON('https://geocoding-api.open-meteo.com/v1/search',
      { name, count: 5, language: 'en', format: 'json' });
    if (seq !== searchSeq) return;  // a newer search already started
    const places = data.results || [];
    if (pickFirst && places.length) return choose(places[0]);

    results.replaceChildren(...places.map(p => {
      const li = document.createElement('li');
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.append(p.name, ' ');
      const region = document.createElement('small');
      region.textContent = [p.admin1, p.country].filter(Boolean).join(', ');
      btn.append(region);
      btn.onclick = () => choose(p);
      li.append(btn);
      return li;
    }));
    if (!places.length) {
      const li = document.createElement('li');
      li.textContent = `No places match “${name}”. Check the spelling or try a nearby city.`;
      results.append(li);
    }
    results.hidden = false;
  } catch (err) {
    console.error(err);
    report(err, 'search');
    setStatus("Couldn't reach the place search. Check your connection and try again.");
  }
}

function choose(p) {
  const name = [...new Set([p.name, p.admin1, p.country])].filter(Boolean).join(', ');
  // ~1 km precision: plenty for weather, and keeps exact positions out of shared links and error reports
  const lat = +p.latitude.toFixed(2), lon = +p.longitude.toFixed(2);
  results.hidden = true;
  q.value = '';
  history.pushState(null, '', `?${new URLSearchParams({ lat, lon, name })}`);
  show(lat, lon, name);
}

$('locate').addEventListener('click', () => {
  if (!navigator.geolocation) {
    return setStatus("This browser can't share your location. Search for a city instead.");
  }
  setStatus('Finding your location…');
  navigator.geolocation.getCurrentPosition(
    pos => choose({ latitude: pos.coords.latitude, longitude: pos.coords.longitude, name: 'Your location' }),
    () => setStatus('Location access is blocked. Allow it in your browser settings, or search for a city.'),
    { timeout: 10000, maximumAge: 600000 },
  );
});

// --- Forecast -----------------------------------------------------------

const DAILY = ['weather_code', 'temperature_2m_max', 'temperature_2m_min', 'precipitation_sum', 'wind_speed_10m_max'];

// Without `models`, Open-Meteo blends its models (best_match)
function getForecast(lat, lon, models) {
  return getJSON('https://api.open-meteo.com/v1/forecast', {
    latitude: lat,
    longitude: lon,
    current: 'temperature_2m,weather_code,wind_speed_10m,is_day',
    daily: DAILY.join(','),
    timezone: 'auto',
    forecast_days: 7,
    ...(models && { models }),
  });
}

let showSeq = 0;  // bumped per place, so answers for a previous place are dropped

// Show the blended forecast straight away, then switch to the most accurate models
async function show(lat, lon, name) {
  const seq = ++showSeq;
  setStatus('Loading forecast…');
  $('compare').hidden = true;
  $('source').textContent = 'Blended forecast. Checking which models have been most accurate here…';
  let f;
  try {
    f = await getForecast(lat, lon);
    if (seq !== showSeq) return;
    render(f, name);
    setStatus('');
  } catch (err) {
    console.error(err);  // the status line below covers fetch and render failures alike
    report(err, 'forecast');
    if (seq === showSeq) setStatus("Couldn't load the forecast. Check your connection and try again.");
    return;
  }
  upgrade(lat, lon, name, seq, f.current);
}

// If this fails, the blended forecast simply stays
async function upgrade(lat, lon, name, seq, current) {
  try {
    const result = await getJSON(`${API_URL}/best-model`, { lat, lon });
    if (seq !== showSeq) return;
    const winners = result.by_days_ahead.flatMap(lead => Object.values(lead.best)).filter(Boolean);
    const models = [...new Set([...winners, 'best_match'])];
    const [daily, filled] = merge(await getForecast(lat, lon, models.join(',')), result);
    if (seq !== showSeq) return;
    render({ current, daily }, name);  // "now" stays the blend's current conditions
    showComparison(result, daily.time, filled);
  } catch (err) {
    console.error(err);
    report(err, 'best-model');
    if (seq === showSeq) $('source').textContent = "Blended forecast. The model comparison isn't available right now.";
  }
}

// Which measure's winner supplies each forecast value. The icon follows the rain winner,
// so it agrees with the rain shown next to it.
const MEASURE_OF = {
  weather_code: 'rain', temperature_2m_max: 'temp', temperature_2m_min: 'temp',
  precipitation_sum: 'rain', wind_speed_10m_max: 'wind',
};

// The results to use for forecast day `day` (0 = today): those judged that many days ahead.
// Days beyond the furthest that can be judged use the furthest-ahead results.
const leadFor = (result, day) => result.by_days_ahead[Math.min(day, result.by_days_ahead.length - 1)];

// The winners and the blend arrive side by side, keys suffixed with the model ID. Each day's value
// comes from that day's winner for its measure (the blend after a tie), and from the blend where
// the winner has no value because its forecast doesn't reach that far.
function merge(f, result) {
  const daily = { time: f.daily.time };
  let filled = false;
  for (const key of DAILY) {
    const blend = f.daily[`${key}_best_match`] || [];
    daily[key] = f.daily.time.map((_, i) => {
      const model = leadFor(result, i).best[MEASURE_OF[key]];
      const own = model ? f.daily[`${key}_${model}`]?.[i] : null;
      if (model && own == null) filled = true;
      return own ?? blend[i] ?? null;
    });
  }
  return [daily, filled];
}

const MEASURES = { temp: 'temperature', rain: 'rain', wind: 'wind' };
const UNITS = { temp: '°', rain: ' mm', wind: ' km/h' };
const listed = words => (words.length < 2 ? words.join('') : `${words.slice(0, -1).join(', ')} and ${words.at(-1)}`);
const plural = n => (n === 1 ? '' : 's');
const ahead = n => (n === 0 ? 'the same day' : `${n} day${plural(n)} ahead`);
const cell = (tag, content) => Object.assign(document.createElement(tag), { textContent: content });

// "16–22 Nov": English dates, like the rest of the page
function period(start, end) {
  const day = iso => { const [y, m, d] = iso.split('-').map(Number); return new Date(y, m - 1, d); };
  return new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short' }).formatRange(day(start), day(end));
}

function showComparison(result, dates, filled) {
  const { start, end, referee } = result;
  let text = `Each day comes from the models that were most accurate that many days ahead, judged against ${referee} weather records for ${period(start, end)}.`;
  if (filled) text += " Where a model's forecast doesn't reach that far, the blended forecast fills in.";
  $('source').textContent = text;

  // Which model each day's temperature, rain and wind come from
  $('picks').replaceChildren(...dates.map((date, i) => {
    const lead = leadFor(result, i);
    const day = cell('th', dayLabel(date, i));
    day.scope = 'row';
    day.append(cell('small', ahead(lead.days_ahead)));
    const row = document.createElement('tr');
    row.append(day, ...Object.keys(MEASURES).map(key => {
      const winner = lead.models.find(m => m.id === lead.best[key]);
      if (!winner) return cell('td', lead.models.some(m => m[key] != null) ? 'Blend (tie)' : 'Blend');
      const pick = cell('td', winner.name);
      pick.append(cell('small', `off by ${winner[key].toFixed(2)}${UNITS[key]}`));
      return pick;
    }));
    return row;
  }));

  // Every model's misses, for the days-ahead picked in the menu
  const menu = $('ahead');
  menu.replaceChildren(...result.by_days_ahead.map(lead =>
    Object.assign(document.createElement('option'), { value: lead.days_ahead, textContent: ahead(lead.days_ahead) })));
  menu.onchange = () => showScores(result.by_days_ahead.find(lead => lead.days_ahead === Number(menu.value)));
  showScores(result.by_days_ahead[0]);

  $('compare-referee').textContent = referee;
  $('compare-period').textContent = period(start, end);
  $('compare').hidden = false;
}

function showScores({ models }) {
  const lowest = Object.fromEntries(Object.keys(MEASURES).map(key =>
    [key, Math.min(...models.map(m => m[key]).filter(v => v != null))]));
  $('ranking').replaceChildren(...models.map(m => {
    const name = cell('th', m.name);
    name.scope = 'row';
    if (m.also?.length) name.append(cell('small', `same as ${listed(m.also)} here`));
    const row = document.createElement('tr');
    row.append(name, ...Object.keys(MEASURES).map(key => {
      const miss = cell('td', m[key] == null ? '—' : `${m[key].toFixed(2)}${UNITS[key]}`);
      miss.classList.toggle('win', m[key] === lowest[key]);
      return miss;
    }));
    return row;
  }));
}

function dayLabel(date, i) {
  if (i === 0) return 'Today';
  const [y, m, d] = date.split('-').map(Number);
  return new Date(y, m - 1, d).toLocaleDateString('en-GB', { weekday: 'short' });
}

function render(f, name) {
  const [city, ...region] = name.split(', ');
  document.title = `${city} weather`;
  $('place').textContent = city;
  $('region').textContent = region.join(', ');

  const c = f.current;
  const [, nowText] = describe(c.weather_code, c.is_day);
  $('now').textContent = `${deg(c.temperature_2m)} and ${nowText.toLowerCase()}. Wind ${Math.round(c.wind_speed_10m)} km/h.`;

  // One shared scale for the week, so bars compare across days
  const d = f.daily;
  const lows = d.temperature_2m_min.filter(v => v != null);
  const highs = d.temperature_2m_max.filter(v => v != null);
  const weekLo = Math.min(...lows), span = (Math.max(...highs) - weekLo) || 1;
  const pct = v => ((v - weekLo) / span) * 100;

  $('days').innerHTML = d.time.map((date, i) => {
    const lo = d.temperature_2m_min[i], hi = d.temperature_2m_max[i];
    const rain = d.precipitation_sum[i], wind = d.wind_speed_10m_max[i];
    const [icon, text] = describe(d.weather_code[i]);
    const label = dayLabel(date, i);
    const bar = lo == null || hi == null ? '' : `<i style="left:${pct(lo)}%;width:${pct(hi) - pct(lo)}%"></i>`;
    return `<li>
      <span class="day">${label}</span>
      <span class="icon" aria-hidden="true">${icon}</span>
      <span class="lo"><span class="sr">low </span>${deg(lo)}</span>
      <span class="bar" aria-hidden="true">${bar}</span>
      <span class="hi"><span class="sr">high </span>${deg(hi)}</span>
      <span class="meta">
        <span class="desc">${text}</span>
        <span class="rain">${rain > 0 ? `${rain.toFixed(1)} mm` : ''}</span>
        <span class="wind">${wind == null ? '' : `${Math.round(wind)} km/h`}</span>
      </span>
    </li>`;
  }).join('');

  $('intro').hidden = true;
  $('forecast').hidden = false;
}

// --- Shareable URLs: ?lat=..&lon=..&name=.. -----------------------------

function loadFromURL() {
  const p = new URLSearchParams(location.search);
  const lat = parseFloat(p.get('lat')), lon = parseFloat(p.get('lon'));
  if (Number.isFinite(lat) && Number.isFinite(lon)) {
    $('intro').hidden = true;
    show(lat, lon, p.get('name') || `${lat}, ${lon}`);
  } else {
    $('intro').hidden = false;
    $('forecast').hidden = true;
    q.focus();
  }
}

window.addEventListener('popstate', loadFromURL);
loadFromURL();
