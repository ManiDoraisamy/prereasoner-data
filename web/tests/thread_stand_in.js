'use strict';

// What turn-renderer.js createThread needs of the elements it draws a chat in: children that are put in, moved and taken
// out. For the tests that run a page's own scripts without a browser: ``create`` makes one of the page's stand-in elements.
const holdsParts = create => ({
  children: [], ownerDocument: {createElement: create},
  replaceChildren(...given) { this.children = given; },
  insertBefore(child, before) {
    this.children = this.children.filter(held => held !== child);
    this.children.splice(before ? this.children.indexOf(before) : this.children.length, 0, child);
    child.parent = this;
  },
  querySelectorAll: () => [],                               // no panel a person could have opened
  remove() { if (this.parent) this.parent.children = this.parent.children.filter(held => held !== this); },
});

// The chat as that element holds it.
const shownIn = element => element.children.map(part => part.innerHTML).join('');

module.exports = {holdsParts, shownIn};
