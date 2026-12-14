/** The version of this web UI bundle (frontend/package.json, through vite.config.ts `define`). */
export const APP_VERSION: string = __APP_VERSION__;

const HEX_SHA = /^[0-9a-f]{7,64}$/i;

/** The first 7 characters of a commit hash; other values ("dev") as they are. */
export function shortSha(sha: string): string {
  return HEX_SHA.test(sha) ? sha.slice(0, 7) : sha;
}

/** `v1.1.0`, or `v1.1.0 (abc1234)` with the build's commit. */
export function versionLabel(version: string, sha?: string | null): string {
  return sha ? `v${version} (${shortSha(sha)})` : `v${version}`;
}
