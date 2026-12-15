/* Trip assistant chat. Messages run as background jobs; agent activity is shown while
   the assistant works, and a change to the trip opens the new version. */
"use strict";

(() => {
  const { api, followJob, escapeHtml, storage } = window.Yatra;
  const panel = document.getElementById("assistant");
  if (!panel) {
    return;
  }
  const dataNode = document.getElementById("plan-data");
  const plan = dataNode ? JSON.parse(dataNode.textContent) : null;
  const store = storage();
  const storeKey = plan ? `yatra.chat.${plan.id}` : "yatra.chat";
  let conversationId = store.getItem(storeKey);
  const messages = document.getElementById("assistant-messages");
  const form = document.getElementById("assistant-form");
  const input = document.getElementById("assistant-input");
  const launcher = document.querySelector(".assistant-launcher");
  let loaded = false;
  let busy = false;

  /* A small, safe Markdown renderer for assistant replies: the text is HTML-escaped first,
     then bold, italics, code, http(s) links, bullet and numbered lists, and simple tables
     are formatted. Nothing in a reply can add its own HTML. */
  function inline(text) {
    return text
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[\s(])\*(?!\s)(.+?)\*(?=[\s).,;:!?]|$)/g, "$1<em>$2</em>")
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>')
      .replace(/(^|\s)(https?:\/\/[^\s<]+[^\s<.,;:!?)])/g, '$1<a href="$2" target="_blank" rel="noopener">$2</a>');
  }

  function renderMarkdown(raw) {
    const lines = escapeHtml(raw).split(/\r?\n/);
    const out = [];
    let list = null;
    let table = null;
    const closeList = () => {
      if (list) {
        out.push(`<${list.tag}>${list.items.map((i) => `<li>${inline(i)}</li>`).join("")}</${list.tag}>`);
        list = null;
      }
    };
    const closeTable = () => {
      if (table) {
        const [head, ...body] = table.filter((row) => !row.every((cell) => /^:?-{2,}:?$/.test(cell)));
        if (!head) {
          table = null;
          return;
        }
        out.push(`<div class="message__table"><table><thead><tr>${head.map((c) => `<th>${inline(c)}</th>`).join("")}</tr></thead>`
          + `<tbody>${body.map((r) => `<tr>${r.map((c) => `<td>${inline(c)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`);
        table = null;
      }
    };
    for (const line of lines) {
      const text = line.trim();
      const bullet = text.match(/^(?:[-*•])\s+(.*)$/);
      const numbered = text.match(/^\d+[.)]\s+(.*)$/);
      if (text.startsWith("|") && text.endsWith("|")) {
        closeList();
        table = table || [];
        table.push(text.slice(1, -1).split("|").map((cell) => cell.trim()));
        continue;
      }
      closeTable();
      if (bullet || numbered) {
        const tag = bullet ? "ul" : "ol";
        if (!list || list.tag !== tag) {
          closeList();
          list = { tag, items: [] };
        }
        list.items.push((bullet || numbered)[1]);
        continue;
      }
      closeList();
      if (!text) {
        continue;
      }
      const heading = text.match(/^#{1,4}\s+(.*)$/);
      out.push(heading ? `<p><strong>${inline(heading[1])}</strong></p>` : `<p>${inline(text)}</p>`);
    }
    closeList();
    closeTable();
    return out.join("");
  }

  function add(role, html) {
    const item = document.createElement("li");
    item.className = `message message--${role}`;
    item.innerHTML = html;
    messages.append(item);
    messages.scrollTop = messages.scrollHeight;
    return item;
  }

  async function loadHistory() {
    if (loaded || !conversationId) {
      return;
    }
    loaded = true;
    try {
      const history = await api(`/api/assistant/${encodeURIComponent(conversationId)}`);
      history.messages.forEach((m) => add(m.role, m.role === "assistant" ? renderMarkdown(m.content) : escapeHtml(m.content)));
    } catch (error) {
      // An unreadable history only means starting fresh.
    }
  }

  function setOpen(open) {
    panel.hidden = !open;
    launcher.hidden = open;
    document.querySelectorAll("[data-assistant-toggle]").forEach((b) => b.setAttribute("aria-expanded", String(open)));
    if (open) {
      loadHistory();
      input.focus();
    } else {
      launcher.focus();
    }
  }

  document.querySelectorAll("[data-assistant-toggle]").forEach((button) => {
    button.addEventListener("click", () => setOpen(panel.hidden));
  });
  panel.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      setOpen(false);
    }
  });

  panel.querySelectorAll("[data-question]").forEach((button) => {
    button.addEventListener("click", () => {
      if (!busy && !input.value.trim()) {
        input.value = button.dataset.question;
        form.requestSubmit();
      }
      input.focus();
    });
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = input.value.trim();
    if (!text || busy) {
      return;
    }
    messages.querySelectorAll("button.chip").forEach(b => b.remove());
    busy = true;
    input.value = "";
    add("user", escapeHtml(text));
    const pending = add("assistant", `<span class="muted">Thinking…</span>`);
    try {
      const started = await api("/api/assistant", {
        method: "POST",
        body: { message: text, version: plan?.version, conversationId: conversationId || undefined, planId: plan ? plan.id : undefined },
      });
      followJob(started.jobId, {
        onEvent: (ev) => {
          if (ev.type === "step" && ev.step?.kind === "tool") {
            pending.textContent = "Checking travel data…";
          } else if (ev.type === "agent" && ev.state === "working") {
            pending.innerHTML = `<span class="muted">${escapeHtml(ev.agent)}: ${escapeHtml(ev.message)}</span>`;
          } else if (ev.type === "result") {
            busy = false;
            conversationId = ev.conversationId;
            store.setItem(storeKey, conversationId);
            if (ev.tripId && !plan) store.setItem("yatra.chat."+ev.tripId, conversationId);
            let html = renderMarkdown(ev.reply);
            if (ev.tripId && (!plan || ev.tripId !== plan.id || ev.version !== plan.version)) {
              const href = `/trips/${ev.tripId}?version=${ev.version}`;
              html += `<p><a href="${href}">Open version ${ev.version}</a></p>`;
            }
            pending.innerHTML = html;
            if (ev.confirmation) {
              for (const choice of ["Confirm", "Cancel"]) {
                const button = document.createElement("button");
                button.className = "chip";
                button.type = "button";
                button.textContent = choice;
                button.onclick = () => {
                  if (busy || input.value.trim()) return;
                  input.value = choice;
                  form.requestSubmit();
                };
                pending.append(button);
              }
            }
          } else if (ev.type === "error") {
            busy = false;
            pending.className = "message message--error";
            pending.textContent = ev.message;
          }
          messages.scrollTop = messages.scrollHeight;
        },
      });
    } catch (error) {
      busy = false;
      pending.className = "message message--error";
      pending.textContent = error.message;
    }
  });
})();
