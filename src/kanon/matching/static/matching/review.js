// Keyboard shortcuts of the review page: j and k move between
// proposals, a opens the acceptance checklist, r rejects, u resets. Each presses a link or
// button the page shows anyway, marked with data-key-action, so everything also works without
// this script. Listening on the document keeps working after HTMX replaces the review part.
"use strict";

const KEY_ACTIONS = { j: "next", k: "previous", a: "accept", r: "reject", u: "reset" };

document.addEventListener("keydown", (event) => {
    if (event.ctrlKey || event.metaKey || event.altKey) {
        return;
    }
    const target = event.target;
    if (target instanceof Element && target.closest("input, textarea, select, [contenteditable]")) {
        return;
    }
    const action = KEY_ACTIONS[event.key];
    const review = document.getElementById("review");
    const element = action && review && review.querySelector(`[data-key-action="${action}"]`);
    if (!element) {
        return;
    }
    event.preventDefault();
    if (element instanceof HTMLDetailsElement) {
        element.open = true;
        element.querySelector("button[type=submit]").focus();
    } else {
        element.click();
    }
});
