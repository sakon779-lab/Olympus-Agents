/* Ask Apollo — on every gateway page (OLY-68). The question goes with the asker's role (the home page's
   role switcher, localStorage 'olympus.role'), the project and what this page shows, to the ask service
   on THIS machine (127.0.0.1:8091, a2a/ask.py). Nodes are built one by one and every text is set as text, never parsed as HTML. */
(function () {
  if (window.__olympusAsk) return; window.__olympusAsk = true;
  const ROLES = [['all', 'ทุกคน'], ['exec', 'ผู้บริหาร'], ['po', 'PO / BA'], ['qa', 'QA'], ['dev', 'Dev / Tech lead'],
    ['ops', 'ดูแลระบบ'], ['sec', 'Security'], ['new', 'น้องใหม่']];
  const SUGGEST = {
    all: ['ตอนนี้มีอะไรรอคนตัดสินบ้าง', 'หน้านี้บอกอะไรฉัน'],
    exec: ['เดือนนี้ส่งมอบไปกี่การ์ด ใช้เงินเท่าไหร่', 'มีอะไรเสี่ยงที่ต้องรู้ไหม'],
    po: ['การ์ดไหนติดอยู่และติดเพราะอะไร', 'การ์ดที่ด่าน 0 ไม่รับ ต้องเขียนอะไรเพิ่ม'],
    qa: ['มีเคสไหนแดงอยู่ และแดงเพราะแอปหรือเทส', 'regression ล่าสุดเป็นยังไง'],
    dev: ['PR ไหนควรรีวิวก่อน', 'ด่าน 3 ปฏิเสธล่าสุดเพราะอะไร'],
    ops: ['daemon กับ Jenkins ปกติไหม', 'มี chain ที่หยุดรออยู่ไหม'],
    sec: ['มี finding ที่ยังเปิดอยู่ไหม', 'มีช่องโหว่ใน dependency ที่ต้องแก้ไหม'],
    new: ['Olympus ทำงานยังไงตั้งแต่การ์ดถึงผลเทส', 'ด่าน 0 ถึง 3 ต่างกันยังไง'],
  };
  const PAGE_SUGGEST = [[/^\/trace\//, 'การ์ดนี้ผ่านครบไหม มีอะไรขาด'], [/^\/monitor/, 'ตอนนี้ chain กำลังทำอะไรอยู่'],
    [/^\/cards/, 'การ์ดไหนใช้เงินมากที่สุด เพราะอะไร'], [/^\/dashboards/, 'แดชบอร์ดไหนควรดูเรื่องอะไร']];
  const local = ['127.0.0.1', 'localhost'].includes(location.hostname);
  const BASE = location.protocol + '//' + location.hostname + ':' + (window.OLYMPUS_ASK_PORT || 8091);
  const URL_ = BASE + '/ask';

  function el(tag, attrs, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (k === 'text') e.textContent = v; else if (k.startsWith('on')) e.addEventListener(k.slice(2), v); else e.setAttribute(k, v);
    }
    for (const c of kids) if (c != null) e.append(c.nodeType ? c : document.createTextNode(String(c)));
    return e;
  }
  const role = () => localStorage.getItem('olympus.role') || 'all';
  const project = () => (document.getElementById('project') || document.getElementById('proj') || {}).value
    || new URLSearchParams(location.search).get('project') || localStorage.getItem('olympus.project') || '';

  /* What the person sees: the page may say it itself (window.olympusAskContext), else its visible text. */
  function pageText() {
    if (typeof window.olympusAskContext === 'function') { try { return String(window.olympusAskContext()); } catch (e) { } }
    const parts = [];
    for (const n of document.body.children) {
      if (n.id === 'ask-drawer' || n.id === 'ask-fab' || n.tagName === 'SCRIPT' || n.tagName === 'STYLE') continue;
      const t = (n.innerText || '').trim(); if (t) parts.push(t);
    }
    return (document.title + '\n' + parts.join('\n')).replace(/\n{3,}/g, '\n\n').slice(0, 6000);
  }

  /* An answer is text. URLs and /trace/ paths become links, **x** bold and `x` code — each built as a
     node with its text set, never parsed as HTML. */
  function render(box, text) {
    box.replaceChildren();
    const re = /(https?:\/\/[^\s)\]>"'`]+|\/trace\/[A-Z][A-Z0-9]*-\d+|\*\*[^*\n]+\*\*|`[^`\n]+`)/g;
    let last = 0, m;
    while ((m = re.exec(text))) {
      box.append(text.slice(last, m.index));
      const t = m[0];
      if (t.startsWith('**')) box.append(el('strong', { text: t.slice(2, -2) }));
      else if (t.startsWith('`')) box.append(el('code', { text: t.slice(1, -1) }));
      else box.append(el('a', { href: t, target: t.startsWith('http') ? '_blank' : '_self', rel: 'noopener', text: t }));
      last = m.index + t.length;
    }
    box.append(text.slice(last));
  }

  const fab = el('button', { id: 'ask-fab', type: 'button', class: 'ask-fab', 'aria-haspopup': 'dialog', 'aria-controls': 'ask-drawer' }, 'ถาม Apollo');
  const sel = el('select', { id: 'ask-role', 'aria-label': 'ตอบในมุมของ' }, ...ROLES.map(r => el('option', { value: r[0], text: r[1] })));
  const ta = el('textarea', { id: 'ask-q', rows: '3', maxlength: '800', placeholder: 'ถามเรื่องที่เห็นบนหน้านี้ หรือเรื่องของ Olympus' });
  const send = el('button', { type: 'button', class: 'ask-send' }, 'ถาม');
  const out = el('div', { class: 'ask-out', 'aria-live': 'polite' });
  /* 👍 / 👎 on the answer just shown: a 👎 asks what was wrong (optional). logs/ask/feedback.jsonl */
  let answerId = '';
  const fbNote = el('input', { type: 'text', class: 'ask-fb-note', maxlength: '1000', placeholder: 'ผิดตรงไหน (ไม่ใส่ก็ได้)', 'aria-label': 'ผิดตรงไหน' });
  const fbSend = el('button', { type: 'button', class: 'ask-close' }, 'ส่ง');
  const fbMsg = el('span', { class: 'ask-note' });
  const up = el('button', { type: 'button', class: 'ask-vote', 'aria-label': 'คำตอบนี้ใช้ได้', title: 'คำตอบนี้ใช้ได้' }, '👍');
  const down = el('button', { type: 'button', class: 'ask-vote', 'aria-label': 'คำตอบนี้ไม่ถูก', title: 'คำตอบนี้ไม่ถูก' }, '👎');
  const fbMore = el('div', { class: 'ask-row', hidden: '' }, fbNote, fbSend);
  const fb = el('div', { class: 'ask-fb', hidden: '' }, el('div', { class: 'ask-row' }, el('span', { class: 'ask-note', text: 'คำตอบนี้' }), up, down, fbMsg), fbMore);
  async function vote(v, note) {
    if (!answerId) return;
    up.setAttribute('aria-pressed', String(v === 'up')); down.setAttribute('aria-pressed', String(v === 'down'));
    try {
      const r = await fetch(BASE + '/feedback', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: answerId, vote: v, note: note || '' }) });
      fbMsg.textContent = r.ok ? (v === 'up' ? 'ขอบคุณครับ' : (note ? 'บันทึกแล้ว ขอบคุณครับ' : 'บันทึกแล้ว')) : 'บันทึกไม่ได้';
    } catch (e) { fbMsg.textContent = 'บันทึกไม่ได้'; }
  }
  up.onclick = () => { fbMore.hidden = true; vote('up'); };
  down.onclick = () => { fbMore.hidden = false; vote('down'); fbNote.focus(); };
  fbSend.onclick = () => { vote('down', fbNote.value.trim()); fbMore.hidden = true; };
  fbNote.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); fbSend.click(); } });
  const sug = el('div', { class: 'ask-sug' });
  const note = el('p', { class: 'ask-note' }, 'Apollo อ่านอย่างเดียว ตอบจากบันทึกของ Olympus พร้อมลิงก์ไปของจริง · ส่งสิ่งที่หน้านี้แสดงไปด้วยเพื่อให้เข้าใจบริบท');
  const close = el('button', { type: 'button', class: 'ask-close', 'aria-label': 'ปิด' }, 'ปิด');
  const drawer = el('aside', { id: 'ask-drawer', class: 'ask-drawer', role: 'dialog', 'aria-modal': 'false', 'aria-labelledby': 'ask-title', hidden: '' },
    el('div', { class: 'ask-hd' }, el('h2', { id: 'ask-title', text: 'ถาม Apollo (คลังความรู้)' }), close),
    el('label', { class: 'ask-row' }, 'ตอบในมุมของ ', sel), sug, ta,
    el('div', { class: 'ask-row' }, send, el('span', { class: 'ask-note', text: 'Ctrl+Enter ส่ง' })), out, fb, note);

  function suggestions() {
    const qs = [...(SUGGEST[sel.value] || SUGGEST.all)];
    for (const [re, q] of PAGE_SUGGEST) if (re.test(location.pathname)) qs.unshift(q);
    sug.replaceChildren(...qs.slice(0, 3).map(q => el('button', { type: 'button', class: 'ask-chip', onclick: () => { ta.value = q; ask(); } }, q)));
  }
  function open(q) {
    sel.value = role(); suggestions(); drawer.hidden = false; fab.setAttribute('aria-expanded', 'true');
    if (q) { ta.value = q; } ta.focus();
    if (!local) { out.className = 'ask-out warn'; out.textContent = 'ถามได้จากเครื่องที่รัน Olympus เท่านั้น (เปิดหน้านี้ที่ http://127.0.0.1:8100)'; send.disabled = true; }
  }
  function shut() { drawer.hidden = true; fab.setAttribute('aria-expanded', 'false'); fab.focus(); }

  async function ask() {
    const q = ta.value.trim(); if (!q || send.disabled) return;
    send.disabled = true; out.className = 'ask-out busy'; out.textContent = 'Apollo กำลังค้นบันทึก… (ปกติไม่เกินหนึ่งนาที)';
    fb.hidden = true; fbMore.hidden = true; fbMsg.textContent = ''; fbNote.value = ''; answerId = '';
    up.removeAttribute('aria-pressed'); down.removeAttribute('aria-pressed');
    try {
      const r = await fetch(URL_, { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question: q, role: sel.value, page: location.pathname, project: project(), context: pageText() }) });
      const d = await r.json();
      out.className = 'ask-out' + (r.ok && d.ok !== false ? '' : ' warn');
      render(out, r.ok ? d.answer : (d.error || ('ตอบไม่ได้ (' + r.status + ')')));
      if (r.ok && d.id) { answerId = d.id; fb.hidden = false; }
    } catch (e) {
      out.className = 'ask-out warn';
      out.textContent = 'ติดต่อ Apollo ไม่ได้ — บริการถามตอบยังไม่เปิด (python -m a2a.ask) · watchdog จะเปิดให้ภายใน 15 นาที';
    } finally { send.disabled = !local; }
  }

  fab.onclick = () => drawer.hidden ? open() : shut();
  close.onclick = shut; send.onclick = ask;
  sel.onchange = () => { localStorage.setItem('olympus.role', sel.value); suggestions(); };
  ta.addEventListener('keydown', e => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); ask(); } });
  drawer.addEventListener('keydown', e => { if (e.key === 'Escape') shut(); });
  window.olympusAsk = open;
  const CSS = `
.ask-fab{position:fixed;right:20px;bottom:20px;z-index:50;min-height:44px;padding:0 18px;border-radius:22px;border:0;
 background:var(--accent,#536d5b);color:var(--on-accent,#fff);font:600 15px Anuphan,system-ui,sans-serif;cursor:pointer;
 box-shadow:0 2px 8px rgba(40,44,38,.25)}
.ask-drawer{position:fixed;right:20px;bottom:76px;z-index:50;width:min(440px,calc(100vw - 40px));max-height:calc(100vh - 110px);
 overflow:auto;display:flex;flex-direction:column;gap:10px;padding:16px;border-radius:6px;background:var(--panel,#f4f2ed);
 color:var(--text,#2e302c);border:1px solid var(--line,#d8d5cb);box-shadow:0 6px 24px rgba(40,44,38,.22);
 font:15px/1.55 Anuphan,system-ui,sans-serif}
.ask-drawer[hidden]{display:none}
.ask-drawer>*{flex-shrink:0}
.ask-hd{display:flex;align-items:center;justify-content:space-between;gap:8px}.ask-hd h2{margin:0;font-size:16px}
.ask-row{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:14px}
.ask-drawer select,.ask-drawer textarea{font:inherit;color:inherit;background:var(--bg,#e6e3dc);border:1px solid var(--line,#d8d5cb);border-radius:4px;padding:6px 8px}
.ask-drawer textarea{width:100%;box-sizing:border-box;resize:vertical}
.ask-sug{display:flex;flex-wrap:wrap;gap:6px}
.ask-chip{font:inherit;font-size:13px;padding:4px 10px;border-radius:14px;border:1px solid var(--line,#d8d5cb);background:var(--panel2,#ebe9e2);color:inherit;cursor:pointer;text-align:left}
.ask-send{font:inherit;font-weight:600;min-height:36px;padding:0 16px;border-radius:4px;border:0;background:var(--accent,#536d5b);color:var(--on-accent,#fff);cursor:pointer}
.ask-send:disabled{opacity:.55;cursor:default}
.ask-close{font:inherit;font-size:14px;min-height:32px;padding:0 10px;border-radius:4px;border:1px solid var(--line,#d8d5cb);background:transparent;color:inherit;cursor:pointer}
.ask-out{white-space:pre-wrap;overflow-wrap:anywhere;font-size:14.5px;padding:10px 12px;border-radius:4px;background:var(--bg,#e6e3dc);min-height:1em}
.ask-out:empty{display:none}.ask-out.busy{color:var(--muted,#63665e)}.ask-out.warn{color:var(--wait-ink,#8a4f17)}
.ask-out a{color:var(--accent-ink,#3e5646)}.ask-out code{font:12.5px ui-monospace,Consolas,monospace;background:var(--panel,#f4f2ed);padding:1px 5px;border-radius:3px}
.ask-note{margin:0;font-size:12.5px;color:var(--muted,#63665e)}
.ask-fb[hidden],.ask-fb [hidden]{display:none}
.ask-vote{font-size:16px;min-width:36px;min-height:32px;border-radius:4px;border:1px solid var(--line,#d8d5cb);background:transparent;cursor:pointer}
.ask-vote[aria-pressed="true"]{background:var(--panel2,#ebe9e2);border-color:var(--accent,#536d5b)}
.ask-fb-note{flex:1;min-width:0;font:inherit;font-size:14px;color:inherit;background:var(--bg,#e6e3dc);border:1px solid var(--line,#d8d5cb);border-radius:4px;padding:5px 8px}
.ask-fab:focus-visible,.ask-drawer :focus-visible{outline:2px solid var(--accent,#536d5b);outline-offset:2px}`;
  document.head.append(el('style', { id: 'ask-style' }, CSS));
  const mount = () => document.body.append(fab, drawer);
  document.readyState === 'loading' ? document.addEventListener('DOMContentLoaded', mount) : mount();
})();
