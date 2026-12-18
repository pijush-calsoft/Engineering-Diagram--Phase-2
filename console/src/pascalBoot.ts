import { loadPlugin } from "@pascal-app/core";
import { configureViewer } from "@pascal-app/viewer";
import { builtinPlugin } from "@pascal-app/nodes";

// Pascal's node registry takes its built-in plugin once a page (a kind registered twice is an error), so the
// viewer (stage D8) and the editor (stage D9) share this one load: the whole plugin, with its editor panels,
// as Pascal's own editor app loads it. Assets resolve on the console's own origin, never on Pascal's hosted
// services (../pascal/vendor/VENDOR.md).
let ready: Promise<void> | null = null;
export function pascalReady(): Promise<void> {
  if (!ready) {
    // Pascal's recorded sounds carry no licence: none is fetched (""). Icons resolve to /icons, where the
    // console serves plain stand-in glyphs (server.py).
    configureViewer({ assetsBaseUrl: "/pascal-assets", iconsBaseUrl: "/icons", sfxBaseUrl: "" });
    ready = loadPlugin(builtinPlugin);
  }
  return ready;
}
