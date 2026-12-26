// One reading position per transcript. Never queue a delayed scroll after a gesture.
(() => {
  if (window.HSASChat) return;
  const controllers = new WeakMap();
  function bind(box) {
    if (controllers.has(box)) return controllers.get(box);
    const threshold = Number(box.dataset.bottomThreshold || 50);
    const near = () => box.scrollHeight - box.clientHeight - box.scrollTop <= threshold;
    const panel = box.parentElement;
    const close = panel.querySelector('#chatClose,#adminChatClose,#closeChatbot');
    const latest = document.createElement('button');
    latest.type = 'button';
    latest.className = 'hsas-latest';
    latest.title = 'Jump to latest message';
    latest.setAttribute('aria-label', latest.title);
    latest.setAttribute('aria-controls', box.id);
    latest.textContent = '↓';
    latest.hidden = true;
    close?.before(latest);
    box.tabIndex = 0;
    box.setAttribute('role','region');
    box.setAttribute('aria-label','Conversation history');

    let following = true;
    function read() {
      if (!box.clientHeight) return;
      following = near();
      latest.hidden = following;
    }
    function bottom() {
      following = true;
      latest.hidden = true;
      if (box.clientHeight) box.scrollTop = box.scrollHeight;
    }
    latest.addEventListener('click', () => {
      box.focus({preventScroll:true});
      bottom();
    });
    box.addEventListener('scroll', read, {passive:true});

    // Only react to the viewport opening or changing size, never dashboard mutations.
    const size = new ResizeObserver(() => {
      if (!box.clientHeight) return;
      if (following) bottom();
      else read();
    });
    size.observe(box);
    // Tables and utility styles can settle after insertion. Observe only the
    // current tail, and stop following as soon as a reader moves away.
    let tail;
    function watchTail() {
      if (tail) size.unobserve(tail);
      tail = box.lastElementChild;
      if (tail) size.observe(tail);
    }
    watchTail();
    const controller = {
      append(row, sent = false) {
        // Measure BEFORE removing the typing indicator. Removing it first makes a
        // reader just above the threshold appear to have returned to the bottom.
        const follow = sent || (box.clientHeight ? near() : following);
        const pending = box.querySelector('#std-chat-typing,#typingRow');
        if (pending) pending.replaceWith(row);
        else box.append(row);
        watchTail();
        if (follow) bottom();
        else read();
      },
      prepend(fragment) {
        const follow = box.clientHeight ? near() : following;
        const height = box.scrollHeight, top = box.scrollTop;
        box.prepend(fragment);
        watchTail();
        if (follow) bottom();
        else if (box.clientHeight) box.scrollTop = top + box.scrollHeight - height;
      }
    };
    controllers.set(box, controller);
    return controller;
  }
  window.HSASChat = {bind};
  document.addEventListener('DOMContentLoaded', () => {
    document.querySelectorAll('#chatMessages,#adminChatMessages').forEach(bind);
  }, {once:true});
})();
