// account.js — who is signed in, as the home page and the chat page show it (ES module): the menu under the round button
// at the top right, the name at the foot of the list of chats, and signing out.
import { auth, signOutUser } from './firebase-init.js';

const at = id => document.getElementById(id);
menuButton(at('accountbtn'), at('accountmenu'));

export function showAccount() {
  const user = auth.currentUser;
  if (!user) return;
  const name = (user.displayName || '').trim() || (user.email || '').trim() || 'Account';
  const initial = name.slice(0, 1).toUpperCase();
  // Text, never markup: the name and the address come from the identity provider.
  const part = (tag, text, more = {}) => Object.assign(document.createElement(tag), {textContent: text, ...more});
  at('accountbtn').textContent = initial;
  at('accountidentity').replaceChildren(part('strong', name), part('span', user.email || ''));
  at('signoutbtn').onclick = signOutHere;
  at('accountwrap').hidden = false;
  at('railuser').replaceChildren(part('span', initial, {className: 'railav'}),
    part('span', name, {className: 'railwho', title: user.email || name}));
  at('railuser').hidden = false;
}

// The chat, the attached sheets and the edits this tab holds are this person's, and go with them: after a sign-out the
// next question of the tab, asked by somebody else, was sent into the chat before it (2026-12-24).
async function signOutHere() {
  await Promise.allSettled([forgetChat(), SHEET_HANDOFF.clear(SS.HOME_DRAFT), SHEET_HANDOFF.clear(SS.PENDING_SHEETS)]);
  await signOutUser();
  location.href = (/^\/reason/.test(location.pathname) ? '/' : location.pathname) + executionQuery();
}
