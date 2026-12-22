# Conventions

## Guards (added after a mistake repeated)
- Report a test, build or fix as passing only after running it in the same task; quote the command and its result, and write "Not verified:" otherwise.
- Fix overflow, clipped text, overlap and low contrast that the browser check reports before calling UI work done.
- Before calling UI work done, render it in the browser at desktop widths (2560px and 1280px) and check overflow, clipped text, overlap and contrast. Do not treat a 390px phone render as a failure.

## WebUI layout (desktop-only by design)
- The WebUI is built for a large desktop monitor: 2560x1440 at 100% scaling. `.app-shell` uses a fixed `--w-min: 2400px` (`webui/styles.css`) and there are no phone breakpoints.
- Phone (390px) layout is out of scope: a horizontal overflow at 390px is expected, not a bug. Tablet layouts are accepted as they are.
- Do not spend work making the overlay responsive on phones. Verify visual changes at 2560px and 1280px only.
- When packaging as a desktop app (Electron), set a large `minWidth` (about 1600-2400) and maximize on launch so the 2400px layout fits.
