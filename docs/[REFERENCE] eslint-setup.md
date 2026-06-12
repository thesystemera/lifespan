# Frontend Quality Pipeline

Runs in under 10 seconds total. Catches dead code, missing imports, undefined variables, and React hook violations before deploy.

## Setup (already done — here for reference)

```bash
cd frontend
npm install --save-dev eslint eslint-plugin-react eslint-plugin-react-hooks eslint-plugin-react-refresh
```

Then create `frontend/eslint.config.js` — the current version is at `E:\LifeSpan\frontend\eslint.config.js`. It includes:

- Browser globals (window, document, localStorage, fetch, WebSocket, etc.)
- React JSX rules (no-undef for JSX tags, no-duplicate-props)
- React Hooks rules (rules-of-hooks, exhaustive-deps)
- General rules (no-unused-vars, no-unreachable, no-duplicate-imports)

The `no-undef` rule is the one that catches missing imports like `SMOOTH_OPTIONS is not defined`.

## Run

```bash
cd frontend

# Lint only (2 seconds)
npm run lint

# Build only (5 seconds)
npm run build

# Both — the full quality check
npm run lint && npm run build
```

## What each step catches

| Tool | Catches | Misses |
|---|---|---|
| `npm run lint` | Unused vars/imports/functions, missing hook deps, duplicate props, unreachable code, extra semicolons | Runtime logic errors |
| `npm run build` | Missing imports, undefined module references, JSX syntax errors | Unused code, hook violations |

## Interpreting output

```
✖ 16 problems (0 errors, 16 warnings)
```

- **errors** — must fix. Build will likely fail or the app will crash at runtime.
- **warnings** — should review. Warnings about `react-hooks/exhaustive-deps` are usually intentional (we don't want the effect to re-run on every dependency change). Warnings about `no-unused-vars` are dead code that can be removed.

## Adding new browser globals

If ESLint flags something like `TextDecoder is not defined`, add it to the `globals` block in `eslint.config.js`:

```js
globals: {
  // ... existing ...
  TextDecoder: 'readonly',  // add new ones here
}
```

## Dev workflow

After any batch of changes to `.jsx` or `.js` files:

```bash
cd frontend && npm run lint && npm run build
```

If both pass → deploy. If lint warns → review. If either errors → fix before deploy.
