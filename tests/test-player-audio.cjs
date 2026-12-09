const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', 'web', 'static', 'player-audio.js'), 'utf8');
const context = { globalThis: {} };
vm.runInNewContext(source, context);
const fx = context.globalThis.musicAudioFx;

assert.equal(typeof fx, 'object');
assert.equal(fx.linearGain(0), 1);
assert.ok(Math.abs(fx.normalizationGainDb({ gain_db: 7.1, true_peak_db: -18, peak_limit_db: -1 }, -6) - 7.1) < 1e-9);
assert.ok(Math.abs(fx.normalizationGainDb({ gain_db: 12, true_peak_db: -2, peak_limit_db: -1 }, 3) - (-2)) < 1e-9);

class AudioParam {
  constructor(value = 1) { this.value = value; }
  setTargetAtTime(value) { this.value = value; }
  cancelScheduledValues() {}
}
class AudioNode {
  constructor() {
    this.connections = [];
    this.gain = new AudioParam(1);
    this.frequency = new AudioParam(1000);
    this.Q = new AudioParam(1);
  }
  connect(node) { this.connections.push(node); }
}
class FakeAudioContext {
  constructor() { this.state = 'suspended'; this.currentTime = 2; this.destination = new AudioNode(); this.sourceCount = 0; }
  createMediaElementSource() { this.sourceCount += 1; this.source = new AudioNode(); return this.source; }
  createGain() { return new AudioNode(); }
  createBiquadFilter() { const node = new AudioNode(); node.type = 'peaking'; return node; }
  resume() { this.state = 'running'; return Promise.resolve(); }
}

const element = { crossOrigin: null };
const graph = fx.createAudioGraph(element, FakeAudioContext);
assert.equal(graph.ensure(), true);
assert.equal(graph.ensure(), true);
assert.equal(graph.context.sourceCount, 1);
assert.equal(element.crossOrigin, 'anonymous');
assert.equal(graph.applyProfile({
  preamp_db: -6,
  filters: [{ type: 'lowshelf', frequency: 105, gain_db: 2, q: 0.7 }],
}), true);
assert.equal(graph.filters[0].type, 'lowshelf');
assert.equal(graph.filters[0].frequency.value, 105);
assert.equal(graph.filters[1].gain.value, 0);
assert.ok(Math.abs(graph.preamp.gain.value - Math.pow(10, -6 / 20)) < 1e-9);
graph.applyProfile(null);
graph.applyNormalization(null);
assert.equal(graph.filters[0].gain.value, 0);
assert.equal(graph.normalization.gain.value, 1);
console.log('player audio graph tests passed');
