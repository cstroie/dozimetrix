// Where to go after signing in: the page the user was sent away from (?next=), but only a path
// on this server. "//evil.example" and "/\evil.example" are other hosts to a browser, and a
// scheme ("https:", "javascript:") is never a path.

/** A same-origin path from ?next=, else "/". */
export function safeNext(raw) {
  if (typeof raw !== 'string' || raw.length > 2000) return '/';
  if (!raw.startsWith('/') || raw.startsWith('//') || raw.startsWith('/\\')) return '/';
  if (/[\u0000-\u001f\\]/.test(raw)) return '/';
  if (/^\/(login|setup)(\/|\?|$)/.test(raw)) return '/';  // not back to the form itself
  return raw;
}
