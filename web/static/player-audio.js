(function (root) {
  const MAX_FILTERS = 16;
  const GAIN_RAMP_SECONDS = 0.08;

  function linearGain(db) {
    const value = Number(db);
    if (!Number.isFinite(value)) return 1;
    return Math.pow(10, Math.max(-60, Math.min(24, value)) / 20);
  }

  function normalizationGainDb(metrics, profilePreampDb = 0) {
    if (!metrics) return 0;
    const requested = Number(metrics.gain_db);
    const peak = Number(metrics.true_peak_db);
    const ceiling = Number(metrics.peak_limit_db);
    const preamp = Number(profilePreampDb) || 0;
    if (![requested, peak, ceiling, preamp].every(Number.isFinite)) return 0;
    return Math.min(requested, ceiling - peak - Math.max(0, preamp));
  }

  function ramp(param, value, context, seconds = GAIN_RAMP_SECONDS) {
    if (param.setTargetAtTime) param.setTargetAtTime(value, context.currentTime, seconds);
    else param.value = value;
  }

  function createAudioGraph(audio, ContextOverride) {
    let context = null;
    let source = null;
    let normalization = null;
    let preamp = null;
    let filters = [];
    let preampDb = 0;
    let currentMetrics = null;

    function ensure() {
      if (context) {
        if (context.state === 'suspended') context.resume().catch(() => {});
        return true;
      }
      const Context = ContextOverride || root.AudioContext || root.webkitAudioContext;
      if (!Context) return false;
      const previousCrossOrigin = audio.crossOrigin;
      try {
        audio.crossOrigin = 'anonymous';
        const nextContext = new Context();
        const nextNormalization = nextContext.createGain();
        const nextPreamp = nextContext.createGain();
        const nextFilters = Array.from({ length: MAX_FILTERS }, () => {
          const node = nextContext.createBiquadFilter();
          node.type = 'peaking';
          node.frequency.value = 1000;
          node.Q.value = 1;
          node.gain.value = 0;
          return node;
        });
        const nextSource = nextContext.createMediaElementSource(audio);
        nextSource.connect(nextNormalization);
        nextNormalization.connect(nextPreamp);
        nextPreamp.connect(nextFilters[0]);
        for (let i = 0; i < nextFilters.length - 1; i++) nextFilters[i].connect(nextFilters[i + 1]);
        nextFilters[nextFilters.length - 1].connect(nextContext.destination);
        context = nextContext;
        source = nextSource;
        normalization = nextNormalization;
        preamp = nextPreamp;
        filters = nextFilters;
        if (context.state === 'suspended') context.resume().catch(() => {});
        return true;
      } catch (e) {
        audio.crossOrigin = previousCrossOrigin;
        return false;
      }
    }

    function applyProfile(profile) {
      if (!ensure()) return false;
      const specs = profile ? profile.filters : [];
      if (!Array.isArray(specs) || specs.length > MAX_FILTERS) return false;
      preampDb = profile ? Number(profile.preamp_db) : 0;
      if (!Number.isFinite(preampDb)) return false;
      ramp(preamp.gain, linearGain(preampDb), context);
      const nyquist = (context.sampleRate || 48000) / 2 - 1;
      for (let i = 0; i < filters.length; i++) {
        const node = filters[i];
        const spec = specs[i];
        if (!spec) {
          node.type = 'peaking';
          ramp(node.frequency, 1000, context);
          ramp(node.Q, 1, context);
          ramp(node.gain, 0, context);
          continue;
        }
        if (!['peaking', 'lowshelf', 'highshelf'].includes(spec.type)) return false;
        const frequency = Number(spec.frequency);
        const q = Number(spec.q);
        const gainDb = Number(spec.gain_db);
        if (![frequency, q, gainDb].every(Number.isFinite) || q <= 0) return false;
        node.type = spec.type;
        ramp(node.frequency, Math.max(10, Math.min(nyquist, frequency)), context);
        ramp(node.Q, q, context);
        ramp(node.gain, gainDb, context);
      }
      if (currentMetrics) applyNormalization(currentMetrics);
      return true;
    }

    function applyNormalization(metrics) {
      if (!ensure()) return null;
      currentMetrics = metrics || null;
      const gainDb = normalizationGainDb(currentMetrics, preampDb);
      ramp(normalization.gain, linearGain(gainDb), context, 0.3);
      return gainDb;
    }

    return {
      ensure,
      applyProfile,
      applyNormalization,
      hasContext: () => !!context,
      get context() { return context; },
      get source() { return source; },
      get normalization() { return normalization; },
      get preamp() { return preamp; },
      get filters() { return filters; },
    };
  }

  root.musicAudioFx = { linearGain, normalizationGainDb, createAudioGraph };
})(typeof globalThis !== 'undefined' ? globalThis : window);
