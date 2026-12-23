// Run with node tests/live-trip.cjs. What the map draws for a tapped live trip. All points are made up.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const file = path.join(__dirname, '../custom_components/clan_radar/frontend/clan-radar.js');
let src = fs.readFileSync(file, 'utf8');
const end = src.indexOf('  const defineCard = ');
assert.ok(end > 0);
src = src.slice(0, end) + '  globalThis.card = { detectTrips, PREF, Card: PeopleMapCard };\n' + src.slice(end);

const el = () => ({ style: {}, dataset: {}, appendChild() {}, querySelector: () => null });
const g = {
  HTMLElement: class {}, customElements: { define() {}, get() {} }, TextEncoder, TextDecoder, URL, URLSearchParams, Intl, performance,
  document: { createElement: el, addEventListener() {}, querySelector: () => null, querySelectorAll: () => [], head: el(), body: el(), currentScript: null },
  navigator: { language: 'en' }, localStorage: { getItem: () => null, setItem() {} }, location: { href: 'http://x/', search: '', pathname: '/', hash: '' },
  console, setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {}, addEventListener() {},
  matchMedia: () => ({ matches: false, addEventListener() {} }), fetch: () => Promise.reject(new Error('no network')),
};
g.window = g;
vm.runInContext(src, vm.createContext(g));
const { detectTrips, PREF, Card } = g.card;
let clock = 0;  // how far time has moved on
g.realNow = Date.now;
g.ahead = () => clock;
vm.runInContext('Date.now = () => realNow() + ahead()', g);

const MIN = 60e3, H = 60 * MIN, now = Date.now();
let pid = 'person.demo', other = null;   // then someone from another home in a clan (fl_remote)

// Two drives a day, each with a stretch filled in later, then the one going on now. Always further east.
function history(days) {
  const pts = [];
  let lon = -100;
  const drive = (t0, mins) => { for (let k = 0; k <= mins * 2; k++) pts.push({ t: t0 + k * MIN / 2, lat: 40, lon: lon += 0.004, spd: 12, bf: k > 3 && k < 9 }); };
  const park = (t0, t1) => { for (let t = t0; t <= t1; t += 5 * MIN) pts.push({ t, lat: 40, lon, spd: 0 }); };
  for (let d = 0, t = now - days * 24 * H + H; d < days * 2; d++, t += 11 * H) { park(t, t + 2 * H); drive(t + 2 * H + MIN, 20); }
  const live = now - 10 * MIN;
  park(pts[pts.length - 1].t + MIN, live - MIN);
  const from = lon;
  drive(live, 10);
  return { pts, from };
}

class Marker { setLngLat() { return this; } addTo() { return this; } remove() {} }

function card(pts) {
  const last = pts[pts.length - 1], sent = {}, c = Object.create(Card.prototype);
  Object.assign(c, {
    sent, _mapReady: true, _config: {}, _ml: { Marker }, _person: pid, _persons: [pid], _panel: 'trips', _pins: {}, _trip: null, _range: null,
    _follow: true, _followTrail: false, _hist: {}, _me: { see: 'all', history: 'all', other_homes: true }, _hass: { user: { id: 'u', is_admin: false }, states: { [pid]: { attributes: { latitude: 40, longitude: last.lon, ...other } } } },
    _mapObj: { getSource: (k) => ({ setData: (d) => { sent[k] = d; } }), getContainer: el },
    _zonesGeo: () => null, _color: () => '#4fd1ff', _stacked: () => false,
  });
  for (const k of ['_playSync', '_drawLive', '_drawDriveEvents', '_fit', '_watch']) c[k] = () => {};
  c._refresh = () => c._draw(false);
  c.load = (p) => { c._hist[pid] = { ok: true, pts: p, trips: detectTrips(p) }; c._draw(false); };
  c.tap = (t) => c._sideClick({ target: { closest: (q) => (q === '[data-trip]' ? { dataset: { trip: String(t.t0) } } : null) } });
  c.load(pts);
  return c;
}
g.innerWidth = 1280; g.innerHeight = 800;

const lons = (data) => data.features.flatMap((f) => (f.geometry.type === 'MultiLineString' ? f.geometry.coordinates.flat() : f.geometry.coordinates).map((q) => q[0]));
const onlyThisDrive = (c, from, why) => {
  for (const k of ['trails', 'filled']) {
    const x = lons(c.sent[k]);
    assert.ok(x.length, `${why}: ${k} is empty`);
    assert.ok(Math.min(...x) >= from - 1e-9, `${why}: ${k} shows an older drive`);
  }
};

for (const who of ['person.demo', 'device_tracker.clan_radar_other']) for (const allMove of [false, true]) for (const days of [1, 3, 7]) {
  pid = who; other = who === 'person.demo' ? null : { fl_remote: true, fl_clan: 'c1', member_id: 'other' };
  const why = `${who}, ${days} days, Show all movement ${allMove ? 'on' : 'off'}`;
  PREF.allMove = allMove;
  const { pts, from } = history(days), c = card(pts);
  const trips = c._hist[pid].trips, live = trips.find((t) => t.live);
  assert.ok(live && trips.length === days * 2 + 1, why);
  c.tap(live);
  onlyThisDrive(c, from, why);

  // The drive ends while it's still open: it stays, and nothing older comes back.
  const stop = pts[pts.length - 1], later = pts.slice();
  clock = 40 * MIN;
  for (let t = stop.t + MIN; t <= now + clock; t += 5 * MIN) later.push({ t, lat: 40, lon: stop.lon, spd: 0 });
  c.load(later);
  assert.ok(!c._hist[pid].trips.some((t) => t.live), why);
  onlyThisDrive(c, from, `${why}, after it ended`);

  // An older trip is still only itself, and without a trip picked everything shows as before.
  const old = c._hist[pid].trips[c._hist[pid].trips.length - 1];
  c.tap(old);
  assert.equal(c.sent.trails.features.length, 0, why);
  assert.ok(Math.max(...lons(c.sent.trip)) <= old.to.lon + 1e-9, why);
  c._trip = null; c._follow = false; c._followTrail = false; c._draw(false);
  assert.ok(Math.min(...lons(c.sent.trails)) < -99.9, `${why}: the whole range should show`);
  clock = 0;
}
// A login that may not see other homes' trips gets none of it, also not the live one.
{
  const { pts } = history(1), c = card(pts);
  c._me = { see: 'all', history: 'all', other_homes: false };
  c.tap(c._hist[pid].trips.find((t) => t.live));
  assert.equal(c.sent.trails.features.length + c.sent.filled.features.length, 0, 'no trips from another home without permission');
}
console.log('ok');
