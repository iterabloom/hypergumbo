# hypergumbo: Back end (DevTools extension)

A DevTools extension for Chrome and Firefox, built from one source. Select an
element in the Elements (Inspector) panel and the **Back end** sidebar pane
says what the server does when you use it: which `handle_event` clause the
element reaches, what that clause does (database writes, files, broadcasts and
which screens receive them, pushes back to the browser), in plain words, and
how sure the map is. A **hypergumbo** panel lists the map's checks and, on
sites where you turn it on, a timeline of the LiveView messages the page
sends and receives, each tied to the clause and branch it ran.

It reads a map that `hypergumbo ui-map` writes from your repository. Phoenix
LiveView only, for now.

## Build

Needs Node 20 or later and nothing else (no npm packages).

```
cd extensions/devtools
node scripts/build.mjs      # writes dist/chrome and dist/firefox
node --test test/*.test.mjs
```

## Load it

- **Chrome or Chromium:** open `chrome://extensions`, turn on Developer mode,
  choose **Load unpacked** and pick `dist/chrome`.
- **Firefox (128 or later):** open `about:debugging#/runtime/this-firefox`,
  choose **Load Temporary Add-on** and pick `dist/firefox/manifest.json`.

## Use it

1. In your app's repository: `hypergumbo ui-map . --out ui_map.json`
2. Open the extension's settings (the **Settings** button in the hypergumbo
   panel, or the extension's options page) and add `ui_map.json` with the
   file picker. Maps stay in the browser's extension storage.
3. Under **Sites**, add your app's host (for example `localhost:4000`), pick
   its map, and mark any host that is production. A production host shows a
   red badge, stronger when the selected element's handler deletes or writes.
4. Open DevTools on the app, select an element, and open the **Back end** tab
   in the Elements sidebar.
5. **Copy for my AI** copies a Markdown bundle: the element, the binding, the
   clause and its effects, and what the timeline saw. Page text and observed
   values are fenced and labelled as data. Values are left out unless you tick
   **include values**.
6. To see which clause and branch actually ran, turn on **Watch frames** for
   the site. The browser asks for permission for that host only. Reload the
   page, use it, and the timeline and the pane show the match.

`node scripts/check-map.mjs ui_map.json` checks, without a browser, that the
pane's lookup lands every trigger the map resolved on its handler clauses.

## The local bridge (optional)

The bridge lets the extension rebuild a map from your checkout, say when the
checkout has moved past the map's commit, open a handler clause in your
editor, and file a report in the repository's tracker. It is a
native-messaging host that comes with hypergumbo; the browser starts it only
for this extension.

1. Install it for your browser and checkouts:
   - Firefox: `hypergumbo browser-bridge install --browser firefox --repo ~/src/myapp --editor code`
   - Chrome or Chromium: the same with `--browser chrome` (or `chromium`,
     `chrome-for-testing`) and `--extension-id <id>`, the id shown for this
     extension on `chrome://extensions`. A Chrome unpacked build's id comes
     from its folder, so loading it from another folder needs a new install.
   - Any other editor: `--editor-command "nvim-qt +{line} {file}"`.
   - `hypergumbo browser-bridge status` shows what is installed;
     `uninstall` removes it.
2. In the extension's settings, **Turn on the bridge**. The browser asks to let
   the extension talk to programs on your computer. **Check it** lists the
   checkouts the bridge serves, each with **Refresh map**.
3. In the pane, each handler clause then has **Open in editor** and **Send to
   tracker**. Sending shows the whole report first (the Copy-for-AI text,
   without values), editable, and files it only when you click **Send this
   report**. One tracker item per clause: a second report on the same clause
   is added to the first as a discussion entry. The tracker runs with
   `--no-auto-sync`, so nothing is pushed.

A map loaded from a file is tied to the checkout with the same folder name;
when two checkouts share a name, pick one in the map's **Checkout** column.

## What it reads and keeps

- The sidebar reads the selected element and its ancestors' `phx-*`, `id`,
  `data-phx-*` and hook `data-*` attributes through `inspectedWindow.eval`.
  It changes nothing on the page.
- The frame observer runs only on hosts where you turned on Watch frames and
  granted the host permission. It wraps the page's `WebSocket` to read
  LiveView messages and never sends or changes one. It records event names,
  the keys of each payload (not the values), a form's `_target`, and which
  events a reply or push carried. That stays in session storage for the tab
  (the last 300 entries) and is gone when the tab or browser closes.
- Nothing leaves the browser except to the local bridge, and only once you
  turn it on. There is no network request and no telemetry; Firefox's
  manifest declares `data_collection_permissions: none`.
- The bridge gets the checkout's key, a clause's file and line, and a report's
  title and text. It answers with the checkout names it serves (not their
  paths), a commit, or a map.
- Page and map text is put on screen as text only, never as HTML.

## Design notes

- **No webextension polyfill.** `src/lib/browser_shim.js` covers the few calls
  the extension makes (devtools, runtime, storage, permissions, scripting,
  tabs, clipboard fallback) in both browsers. This departs from the design,
  which planned on Mozilla's polyfill; the shim keeps the build to plain Node
  with no dependencies.
- The background script is one file listed as both `service_worker`
  (Chrome) and `scripts` (Firefox). `scripts/build.mjs` bundles it, and the
  observer relay, from ES modules into classic scripts.
- The observer runs in the page's own world (`world: "MAIN"`) at
  `document_start`, so it sees sockets opened during page load. A relay in the
  isolated world checks each message's shape before passing it on.
- Only the background script opens the native port, one port per request,
  closed after the last reply; a rebuilt map comes in chunks under the 1 MB a
  browser takes from a host, and is checked like a file before it is stored.

## Not yet checked in a browser

The tests run the extension's logic, its manifests, the bundled background and
relay, the facts expression and the observer in Node with fake browser objects.
Nobody has loaded this build in a browser yet. To check by hand, on a local
live_beats:

- [ ] Chrome and Firefox both load the build without manifest warnings.
- [ ] The sidebar pane appears under Elements (Chrome) and Inspector
      (Firefox), and updates on selection.
- [ ] Every resolved trigger shows the right clause (the S1 exit check).
- [ ] With Watch frames on, uploading an mp3 picks the upload form's
      `validate` clause by `_target`, and play and pause pick their branches
      (the S2 exit check).
- [ ] Firefox runs the MAIN-world content script registered at run time
      (Firefox 128 added `world` for `scripting.registerContentScripts`).
- [ ] `storage.session` works from the devtools page in Firefox.
- [ ] The bridge (the S3 exit check), on Linux and macOS, in Chrome and
      Firefox: the settings page turns it on and lists the checkouts;
      Refresh map loads a new map; Open in editor opens the file at the line;
      Send to tracker files one item and a second report discusses it; and a
      host manifest that lists another extension is refused.
- [ ] Firefox grants `nativeMessaging` as an optional permission at run time
      (the manifest lists it under `optional_permissions`).
- [ ] The native-messaging folder names used for `chrome-for-testing` on Linux
      and macOS (`hypergumbo browser-bridge status` prints them).
