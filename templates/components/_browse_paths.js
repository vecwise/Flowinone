(function initializeBrowsePaths(global) {
  'use strict';
  const isNavigatorPath = (path) => path === '/navigator' || path === '/navigator/';
  const isBrowsePath = (path) => isNavigatorPath(path) || path.startsWith('/navigator/views/')
    || /^\/albums\/[^/]+\/$/.test(path)
    || path === '/search'
    || /^\/(both|folders|chrome|chrome_youtube|EAGLE_folders|EAGLE_tags|EAGLE_smart_folders|EAGLE_smart_folder|EAGLE_folder|EAGLE_tag|EAGLE_stream)\//.test(path);
  global.FlowinoneBrowsePaths = {isNavigatorPath, isBrowsePath};
}(window));
