/**
 * Time limits for the tests and waits that drive a whole heavy screen: the Model Routes page with its React Flow canvas,
 * the Users, Settings, Backends and kiosk pages, or the app shell. That screen is what they check, so it cannot be a
 * stand-in (where a heavy part was only incidental, it is one: see redirect.test.tsx and KioskTopology.test.tsx).
 *
 * On an idle machine these tests take 0.75-1.7 s and these waits 0.12-0.5 s, mostly React and jsdom drawing the page
 * for the first time in a fresh worker. `npm test` runs one worker per CPU thread (15 on an 8-core, 16-thread
 * machine), and there they ran up to 6x slower: past vitest's 5 s per test and Testing Library's 1 s per wait, at
 * random. Only the limit grows; what the tests check is unchanged, and every other test keeps the defaults.
 */

/** A test's own limit (vitest's default is 5 s), passed as the last argument of `it`. */
export const SLOW_TEST = 20_000;

/** One wait (Testing Library's default is 1 s) on such a screen's first render, a reload or a move to another page. */
export const SLOW_WAIT = { timeout: 5_000 };
