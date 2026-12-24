// Run with node tests/playback-start.cjs. Playing a trip starts when they left, not at the stop's last reading (#191).
// All points are made up.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const file = path.join(__dirname, '../custom_components/clan_radar/frontend/clan-radar.js');
let src = fs.readFileSync(file, 'utf8');
const end = src.indexOf('  const defineCard = ');
assert.ok(end > 0);
src = src.slice(0, end) + '  globalThis.card = { detectTrips, Card: PeopleMapCard };\n' + src.slice(end);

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
const { detectTrips, Card } = g.card;

const MIN = 60e3, H = 60 * MIN, now = Date.now();
// Parked all evening, the phone quiet overnight, then a 5-minute drive in the morning and parked again.
const pts = [];
const night = now - 10 * H, morning = now - H;
for (let t = night - 2 * H; t <= night; t += 5 * MIN) pts.push({ t, lat: 40, lon: -100, spd: 0 });
let lon = -100;
for (let k = 1; k <= 10; k++) pts.push({ t: morning + k * MIN / 2, lat: 40, lon: lon += 0.004, spd: 15 });
for (let t = morning + 6 * MIN; t <= morning + 30 * MIN; t += 2 * MIN) pts.push({ t, lat: 40, lon, spd: 0 });

const trips = detectTrips(pts);
assert.equal(trips.length, 1);
const trip = trips[0];
assert.ok(trip.pts[0].t === night, 'the trip begins with the evening\'s last reading');
assert.ok(trip.t0 > night + 8 * H, 'but it left in the morning');

const bar = { classList: { add() {}, remove() {}, contains: () => false }, style: {}, innerHTML: '', querySelector: () => ({ setAttribute() {}, style: {} }) };
const c = Object.create(Card.prototype);
Object.assign(c, { _root: { querySelector: (q) => (q === '.playbar' ? bar : null), activeElement: null }, _play: null });
c._playSync(trip);
const P = c._play;
assert.ok(P, 'playback is ready');
assert.equal(P.t0, trip.t0, 'playback starts when they left');
assert.ok(P.dur <= 10 * MIN, `playback lasts the drive, not the night: ${Math.round(P.dur / MIN)} min`);
assert.equal(P.pts[0].lat, 40);
assert.equal(P.pts[0].lon, -100, 'it still starts from where they were parked');
assert.equal(trip.pts[0].t, night, 'the trip itself is left as it was');
console.log('ok');
