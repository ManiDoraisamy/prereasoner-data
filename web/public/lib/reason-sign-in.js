// reason-sign-in.js — the workbook page's sign-in (ES module): the chat opens as the account signed in (workbook.js run).
// ensureSignedIn resolves the uid, resolves null when redirecting to Google, and THROWS when a
// redirect came back without a session (the loop-breaker) — show that instead of looping.
import { ensureSignedIn } from "/lib/firebase-init.js";
import { showAccount } from "/lib/account.js";
signInReady();
try { if (await ensureSignedIn()){ showAccount(); run(); } }
catch (error) { fail(signInFailure(error),{way:'reload'}); }
