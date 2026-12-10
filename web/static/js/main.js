// Kessler Lookout — start-up
(async function init() {
  $('tleTextArea').addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      submitCustomTle();
    }
  });

  initCatalogControls();
  initTableSorting();
  loadConfigDefaults();

  if (!window.THREE) {
    $('globeLoading').textContent = 'Three.js could not be loaded; the globe is unavailable.';
  } else {
    initGlobe();
  }

  await loadCatalogStatus();
  initTimeline();
  reloadList();
  if (earthView) {
    try {
      await loadIndex();
    } catch (e) {
      $('globeLoading').textContent = 'Could not load catalog positions.';
      setConn(false, 'Updates unavailable');
    }
  }
})();
