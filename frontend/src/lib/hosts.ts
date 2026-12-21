/** Hosts in URLs and next to ports. An IPv6 literal is bracketed exactly once, whichever form it comes in:
 * `location.hostname` already brackets one ("[::1]"), a bind address or a typed value does not ("::1"). */

/** `host` without the brackets of an IPv6 literal ("[::1]" -> "::1"); any other host unchanged. */
export function bareHost(host: string): string {
  return host.replace(/^\[(.*)\]$/, "$1");
}

/** `host` as it goes into a URL or before a port: an IPv6 literal in one pair of brackets. */
export function urlHost(host: string): string {
  const bare = bareHost(host);
  return bare.includes(":") ? `[${bare}]` : bare;
}

/** "host:port", the host written as `urlHost` writes it. */
export function hostPort(host: string, port: number | string): string {
  return `${urlHost(host)}:${port}`;
}
