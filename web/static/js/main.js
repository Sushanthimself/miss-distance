// Kessler Lookout — start-up
(async function init() {
  $('tleTextArea').addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      submitCustomTle();
    }
  });

  initCatalogControls();
  initConstellations();
  initTableSorting();
  loadConfigDefaults();

  if (!window.THREE) {
    $('globeLoading').textContent = 'Three.js could not be loaded; the globe is unavailable.';
  } else {
    initGlobe();
  }

  await loadCatalogStatus();
  initTimeline();
  const startConst = new URLSearchParams(location.search).get('constellation') || '';
  const constsReady = loadConstellations();
  if (!startConst) reloadList();
  if (earthView) {
    try {
      await loadIndex();
    } catch (e) {
      $('globeLoading').textContent = 'Could not load catalog positions.';
      setConn(false, 'Updates unavailable');
    }
  }
  await constsReady;
  if (startConst) {
    if (constellations.some((c) => c.key === startConst)) setConstellation(startConst);
    else { syncConstellationUrl(''); reloadList(); }   // unknown key in the link
  }
})();
