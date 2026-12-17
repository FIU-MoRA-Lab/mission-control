# Mission Control documentation

From `docs/` with Node 24 and npm, run `npm ci` then `npm run dev -- --background`. Use `npm run dev -- status` to find the URL and `npm run dev -- stop` to shut down.

Edit `src/content/docs/` and update the sidebar in `astro.config.mjs`. Run `npm run build` to generate the static site and search index in `dist/`. Application examples assume the repository root.
