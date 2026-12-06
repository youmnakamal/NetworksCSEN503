/*
 * client/app.js   (owner: Person 3)
 *
 * The brain of the phone page.
 *
 *  - logs in / registers over a WebSocket (protocol: JSON or TEXT, see protocol.js)
 *  - shows users, groups and one separate chat log per conversation
 *  - OFFLINE SYNC: remembers the id of the last message it saw (`cursor`). After a
 *    reconnect it sends that number to the server, which replays everything newer.
 *    The page reconnects by itself - no manual refresh.
 *  - NO LOSS: a message you send is kept in an "outbox" (saved in the browser) until the
 *    server acknowledges it. If the connection drops, it is sent again after reconnecting.
 *  - NO DUPLICATES: every message gets a random id when it is created. Re-sending uses
 *    the SAME id and the server stores it only once. The page also ignores a message it
 *    has already shown.
 *  - measures the round-trip time (send -> acknowledgement) for the performance report.
 */
'use strict';

const $ = (id) => document.getElementById(id);

// ----------------------------------------------------------------------------
// State
// ----------------------------------------------------------------------------
const state = {
  username: null,
  token: null,
  protocolName: 'json',
  codec: null,
  ws: null,
  loggedIn: false,
  wantConnection: false,        // true while we should be connected (reconnect if dropped)
  loginRequest: null,           // the first login/register message (holds the password) - cleared after login
  retryDelay: 1000,
  reconnectTimer: null,

  users: [],                    // all registered usernames
  online: new Set(),            // usernames that are online now
  groups: {},                   // group name -> members (only my groups)

  messages: new Map(),          // key "sender:id" -> message  (everything we know about)
  cursor: 0,                    // id of the newest message we have seen
  pending: [],                  // outbox: messages not yet acknowledged
  current: null,                // open chat: {type:'user'|'group', name, id:'u:sara'}
  unread: {},                   // chat id -> unread counter
  forceScroll: false,

  sentAt: {},                   // message id -> time it was sent (for round-trip time)
  rtts: [],                     // measured round-trip times in ms
};

const SESSION_KEY = 'chat_session';
const STATUS_MARK = { queued: '\u23F3', sending: '\u2026', sent: '\u2713', delivered: '\u2713\u2713', failed: '\u2717 failed' };

// ----------------------------------------------------------------------------
// Small helpers
// ----------------------------------------------------------------------------
function el(tag, className, text) {
  const e = document.createElement(tag);
  if (className) e.className = className;
  if (text !== undefined) e.textContent = text;     // textContent => no HTML injection
  return e;
}

function readJSON(key, fallback) {
  try {
    const raw = localStorage.getItem(key);
    return raw === null ? fallback : JSON.parse(raw);
  } catch (e) { return fallback; }
}

function writeJSON(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch (e) { /* storage full or blocked */ }
}

function newId() {
  // 16 random hex characters; crypto.getRandomValues also works on plain http pages
  const bytes = new Uint8Array(8);
  if (window.crypto && window.crypto.getRandomValues) window.crypto.getRandomValues(bytes);
  else for (let i = 0; i < bytes.length; i++) bytes[i] = Math.floor(Math.random() * 256);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

const userKey = (name, what) => `chat_${name.toLowerCase()}_${what}`;

function loadUserState(name) {
  state.messages = new Map();
  for (const m of readJSON(userKey(name, 'messages'), [])) state.messages.set(m.key, m);
  state.cursor = Number(readJSON(userKey(name, 'cursor'), 0)) || 0;
  state.pending = readJSON(userKey(name, 'pending'), []);
  state.unread = {};
  state.current = null;
  state.rtts = [];
  state.sentAt = {};
}

function saveUserState() {
  if (!state.username) return;
  writeJSON(userKey(state.username, 'messages'), Array.from(state.messages.values()).slice(-1000));
  writeJSON(userKey(state.username, 'cursor'), state.cursor);
  writeJSON(userKey(state.username, 'pending'), state.pending);
}

// Many messages can arrive at once (offline sync). Saving and drawing are therefore
// "scheduled" so they happen once per burst instead of once per message.
let renderTimer = null;
let saveTimer = null;
function scheduleRender() {
  if (renderTimer) return;
  renderTimer = setTimeout(() => { renderTimer = null; renderAll(); }, 30);
}
function scheduleSave() {
  if (saveTimer) return;
  saveTimer = setTimeout(() => { saveTimer = null; saveUserState(); }, 300);
}

let noticeTimer = null;
function showNotice(text) {
  const box = $('notice');
  box.textContent = text;
  box.classList.remove('hidden');
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => box.classList.add('hidden'), 4500);
}

// ----------------------------------------------------------------------------
// Screens
// ----------------------------------------------------------------------------
function showLogin(message) {
  $('chatView').classList.add('hidden');
  $('loginView').classList.remove('hidden');
  $('loginError').textContent = message || '';
  setLoginBusy(false);
}

function showChat() {
  $('loginView').classList.add('hidden');
  $('chatView').classList.remove('hidden');
  $('me').textContent = state.username;
  renderAll();
}

function setLoginBusy(busy) {
  $('loginBtn').disabled = busy;
  $('registerBtn').disabled = busy;
}

// ----------------------------------------------------------------------------
// Connection handling
// ----------------------------------------------------------------------------
function firstFrame() {
  // The first message after connecting: password login/registration, or a token resume.
  if (state.loginRequest) return state.loginRequest;
  return { type: 'login', username: state.username, token: state.token, since: state.cursor };
}

function openSocket() {
  if (!state.wantConnection) return;
  closeSocket();
  updateStatus('connecting');
  const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:';
  let ws;
  try {
    ws = new WebSocket(`${scheme}//${location.host}/${state.protocolName}`);
  } catch (e) {
    scheduleReconnect();
    return;
  }
  state.ws = ws;
  ws.onopen = () => ws.send(state.codec.encode(firstFrame()));
  ws.onmessage = (event) => { if (state.ws === ws) handleFrame(event.data); };
  ws.onclose = (event) => onSocketClosed(ws, event);
  ws.onerror = () => { /* onclose is called right after */ };
}

function closeSocket() {
  const ws = state.ws;
  state.ws = null;
  state.loggedIn = false;
  if (ws) {
    ws.onopen = ws.onmessage = ws.onclose = ws.onerror = null;
    try { ws.close(); } catch (e) { /* already closed */ }
  }
}

function scheduleReconnect() {
  clearTimeout(state.reconnectTimer);
  state.reconnectTimer = setTimeout(openSocket, state.retryDelay);
  state.retryDelay = Math.min(state.retryDelay * 1.6, 5000);
}

function reconnectNow() {
  if (!state.wantConnection) return;
  clearTimeout(state.reconnectTimer);
  state.retryDelay = 1000;
  openSocket();
}

function onSocketClosed(ws, event) {
  if (state.ws !== ws) return;               // an old socket we already replaced
  state.ws = null;
  state.loggedIn = false;
  updateStatus('offline');

  if (event.code === 4000) {                 // the server says: you logged in on another device
    stopConnection('You logged in on another device. Log in again to use this one.');
    return;
  }
  if (state.loginRequest) {                  // never got logged in: the server is unreachable
    stopConnection('Cannot reach the server. Check the Wi-Fi and the server address.');
    return;
  }
  if (state.wantConnection) scheduleReconnect();   // normal case: connection dropped, try again
}

function stopConnection(message) {
  state.wantConnection = false;
  clearTimeout(state.reconnectTimer);
  closeSocket();
  state.loginRequest = null;
  showLogin(message);
}

function updateStatus(kind) {
  const box = $('status');
  if (!box) return;
  if (kind === undefined) kind = state.loggedIn ? 'online' : (state.wantConnection ? 'connecting' : 'offline');
  box.className = 'status ' + kind;
  box.textContent = kind === 'online' ? `Online \u00B7 ${state.protocolName.toUpperCase()} protocol`
    : kind === 'connecting' ? 'Connecting\u2026'
    : 'Offline \u00B7 messages will be sent when you are back';
}

// ----------------------------------------------------------------------------
// Sending
// ----------------------------------------------------------------------------
function transmit(frame) {
  // Send now if we can; otherwise it stays in the outbox until we reconnect.
  if (!state.loggedIn || !state.ws || state.ws.readyState !== WebSocket.OPEN) return false;
  state.sentAt[frame.id] = performance.now();
  state.ws.send(state.codec.encode(frame));
  const m = state.messages.get(`${state.username}:${frame.id}`);
  if (m && m.status === 'queued') m.status = 'sending';
  return true;
}

function sendText(text) {
  if (!text.trim() || !state.current) return false;
  if (text.length > 2000) { showNotice('Messages can have at most 2000 characters.'); return false; }

  const id = newId();
  const isGroup = state.current.type === 'group';
  const frame = isGroup ? { type: 'group_chat', id, group: state.current.name, text }
                        : { type: 'chat', id, to: state.current.name, text };

  state.messages.set(`${state.username}:${id}`, {
    key: `${state.username}:${id}`, kind: frame.type, mid: null, id, from: state.username,
    to: frame.to || '', group: frame.group || '', text, ts: 0, localTs: Date.now(), status: 'queued',
  });
  state.pending.push(frame);                 // outbox: stays here until acknowledged
  saveUserState();                           // persist before attempting network delivery
  transmit(frame);
  state.forceScroll = true;
  scheduleSave();
  scheduleRender();
  return true;
}

// ----------------------------------------------------------------------------
// Receiving
// ----------------------------------------------------------------------------
function handleFrame(data) {
  let msg;
  try { msg = state.codec.decode(data); } catch (e) { console.warn('Bad frame', data, e); return; }

  switch (msg.type) {
    case 'login_ok': onLoginOk(msg); break;
    case 'error': onError(msg); break;
    case 'user_list':
      state.users = msg.users;
      state.online = new Set(msg.online);
      state.groups = msg.groups;
      scheduleRender();
      break;
    case 'chat':
    case 'group_chat': addServerMessage(msg); break;
    case 'ack': onAck(msg); break;
    case 'group_joined':
      openChat('group', msg.group);
      break;
    case 'synced': scheduleRender(); break;
    default: break;
  }
}

function onLoginOk(msg) {
  state.loggedIn = true;
  state.username = msg.username;
  state.token = msg.token;
  state.loginRequest = null;                 // forget the password
  state.retryDelay = 1000;
  writeJSON(SESSION_KEY, { username: state.username, token: state.token, protocol: state.protocolName });
  $('password').value = '';
  setLoginBusy(false);
  showChat();
  updateStatus('online');
  for (const frame of state.pending) transmit(frame);   // send everything that was waiting
}

function onError(msg) {
  if (!state.loggedIn) {
    // Login/registration failed (or the saved session expired)
    const resuming = !state.loginRequest;
    if (resuming) localStorage.removeItem(SESSION_KEY);
    stopConnection(resuming ? 'Your session expired. Please log in again.' : msg.error);
    return;
  }
  if (msg.id) {                              // the server rejected one of our messages: do not retry it
    state.pending = state.pending.filter((f) => f.id !== msg.id);
    const m = state.messages.get(`${state.username}:${msg.id}`);
    if (m) m.status = 'failed';
    scheduleSave();
    scheduleRender();
  }
  showNotice(msg.error);
}

function onAck(msg) {
  state.pending = state.pending.filter((f) => f.id !== msg.id);
  const m = state.messages.get(`${state.username}:${msg.id}`);
  if (m) {
    m.mid = msg.mid;
    m.status = msg.delivered > 0 ? 'delivered' : 'sent';
  }
  if (state.sentAt[msg.id] !== undefined) {              // round-trip time: send -> acknowledgement
    state.rtts.push(performance.now() - state.sentAt[msg.id]);
    delete state.sentAt[msg.id];
    if (state.rtts.length > 200) state.rtts.shift();
    updateRtt();
  }
  scheduleSave();
  scheduleRender();
}

function chatIdOf(m) {
  if (m.kind === 'group_chat') return 'g:' + m.group;
  return 'u:' + (m.from === state.username ? m.to : m.from);
}

function addServerMessage(msg) {
  const key = `${msg.from}:${msg.id}`;
  const known = state.messages.get(key);
  if (known) {
    // We already have it (our own message coming back, or a repeat after reconnecting)
    known.mid = msg.mid;
    known.ts = msg.ts;
    if (known.status === 'queued' || known.status === 'sending') known.status = 'sent';
  } else {
    const m = {
      key, kind: msg.type, mid: msg.mid, id: msg.id, from: msg.from, to: msg.to || '',
      group: msg.group || '', text: msg.text, ts: msg.ts, localTs: msg.ts * 1000, status: 'sent',
    };
    state.messages.set(key, m);
    const id = chatIdOf(m);
    const viewing = state.current && state.current.id === id;
    if (msg.from !== state.username && !viewing) state.unread[id] = (state.unread[id] || 0) + 1;
  }
  if (msg.mid > state.cursor) state.cursor = msg.mid;
  if (msg.from === state.username) state.pending = state.pending.filter((f) => f.id !== msg.id);
  scheduleSave();
  scheduleRender();
}

// ----------------------------------------------------------------------------
// Drawing the screen
// ----------------------------------------------------------------------------
function renderAll() {
  renderSidebar();
  renderMessages();
  updateStatus();
  updateRtt();
}

function renderSidebar() {
  const users = $('userList');
  users.replaceChildren();
  const others = state.users.filter((u) => u !== state.username)
    .sort((a, b) => (state.online.has(b) - state.online.has(a)) || a.localeCompare(b));
  if (!others.length) users.append(el('li', 'empty', 'No other users yet. Ask a teammate to create an account.'));
  for (const name of others) {
    const li = el('li', state.current && state.current.id === 'u:' + name ? 'active' : '');
    li.append(el('span', 'dot' + (state.online.has(name) ? ' on' : '')), el('span', 'name', name));
    const unread = state.unread['u:' + name];
    if (unread) li.append(el('span', 'badge', String(unread)));
    li.addEventListener('click', () => openChat('user', name));
    users.append(li);
  }

  const groups = $('groupList');
  groups.replaceChildren();
  const names = Object.keys(state.groups).sort((a, b) => a.localeCompare(b));
  if (!names.length) groups.append(el('li', 'empty', 'No groups yet. Join or create one below.'));
  for (const name of names) {
    const li = el('li', state.current && state.current.id === 'g:' + name ? 'active' : '');
    li.append(el('span', 'name', '# ' + name));
    const unread = state.unread['g:' + name];
    if (unread) li.append(el('span', 'badge', String(unread)));
    li.addEventListener('click', () => openChat('group', name));
    groups.append(li);
  }
}

function compareMessages(a, b) {
  // Server order (mid) first; messages the server has not numbered yet go to the end.
  if (a.mid != null && b.mid != null) return a.mid - b.mid;
  if (a.mid != null) return -1;
  if (b.mid != null) return 1;
  return a.localTs - b.localTs;
}

function formatTime(m) {
  const d = new Date(m.ts ? m.ts * 1000 : m.localTs);
  return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

function renderMessages() {
  const box = $('messages');
  const input = $('messageInput');
  input.disabled = !state.current;
  $('sendBtn').disabled = !state.current;

  if (!state.current) {
    $('chatTitle').textContent = 'Select a chat';
    $('chatSub').textContent = '';
    box.replaceChildren(el('div', 'empty-chat', 'Choose a user or a group on the left.'));
    return;
  }

  $('chatTitle').textContent = state.current.type === 'group' ? '# ' + state.current.name : state.current.name;
  $('chatSub').textContent = state.current.type === 'group'
    ? (state.groups[state.current.name] || []).join(', ')
    : (state.online.has(state.current.name) ? 'online' : 'offline');

  const chatId = state.current.id;
  const list = Array.from(state.messages.values()).filter((m) => chatIdOf(m) === chatId).sort(compareMessages);
  const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 120;

  const frag = document.createDocumentFragment();
  if (!list.length) frag.append(el('div', 'empty-chat', 'No messages yet. Say hello!'));
  for (const m of list) {
    const mine = m.from === state.username;
    const bubble = el('div', 'msg' + (mine ? ' mine' : ''));
    if (state.current.type === 'group' && !mine) bubble.append(el('div', 'who', m.from));
    bubble.append(el('div', '', m.text));
    bubble.append(el('div', 'meta', formatTime(m) + (mine ? '  ' + (STATUS_MARK[m.status] || '') : '')));
    frag.append(bubble);
  }
  box.replaceChildren(frag);
  if (state.forceScroll || nearBottom) box.scrollTop = box.scrollHeight;
  state.forceScroll = false;
}

function updateRtt() {
  const box = $('rttBox');
  if (!box) return;
  const n = state.rtts.length;
  if (!n) { box.textContent = 'Round-trip time: no data yet (send a message)'; return; }
  const avg = state.rtts.reduce((a, b) => a + b, 0) / n;
  box.textContent = `Round-trip (send \u2192 ack): last ${state.rtts[n - 1].toFixed(1)} ms, `
    + `avg ${avg.toFixed(1)} ms, max ${Math.max(...state.rtts).toFixed(1)} ms (${n} msgs, ${state.protocolName.toUpperCase()})`;
}

function openChat(type, name) {
  state.current = { type, name, id: (type === 'group' ? 'g:' : 'u:') + name };
  state.unread[state.current.id] = 0;
  state.forceScroll = true;
  $('chatView').classList.add('show-chat');
  renderAll();
  if (window.matchMedia('(min-width: 760px)').matches) $('messageInput').focus();
}

// ----------------------------------------------------------------------------
// Login / logout
// ----------------------------------------------------------------------------
function startLogin(kind) {                  // kind: 'login' or 'register'
  const username = $('username').value.trim();
  const password = $('password').value;
  if (!username || !password) { $('loginError').textContent = 'Please enter a username and a password.'; return; }

  state.protocolName = $('protocolSelect').value;
  state.codec = Protocols.get(state.protocolName);
  state.username = username;
  state.token = null;
  loadUserState(username);                   // messages and cursor remembered on this device
  state.loginRequest = kind === 'register'
    ? { type: 'register', username, password }
    : { type: 'login', username, password, since: state.cursor };
  state.wantConnection = true;
  state.retryDelay = 1000;
  $('loginError').textContent = '';
  setLoginBusy(true);
  openSocket();
}

function resumeSession(session) {
  state.protocolName = session.protocol === 'text' ? 'text' : 'json';
  state.codec = Protocols.get(state.protocolName);
  state.username = session.username;
  state.token = session.token;
  state.loginRequest = null;
  loadUserState(session.username);
  state.wantConnection = true;
  showChat();                                // show the saved chats right away, even if offline
  openSocket();
}

function logout() {
  state.wantConnection = false;
  clearTimeout(state.reconnectTimer);
  closeSocket();
  saveUserState();
  localStorage.removeItem(SESSION_KEY);
  state.username = null;
  state.token = null;
  state.users = [];
  state.online = new Set();
  state.groups = {};
  state.current = null;
  $('chatView').classList.remove('show-chat');
  showLogin('');
}

// ----------------------------------------------------------------------------
// Start-up and event wiring
// ----------------------------------------------------------------------------
function init() {
  $('loginForm').addEventListener('submit', (e) => { e.preventDefault(); startLogin('login'); });
  $('registerBtn').addEventListener('click', () => startLogin('register'));
  $('logoutBtn').addEventListener('click', logout);

  $('composer').addEventListener('submit', (e) => {
    e.preventDefault();
    if (sendText($('messageInput').value)) $('messageInput').value = ''; 
  });

  $('groupForm').addEventListener('submit', (e) => {
    e.preventDefault();
    const name = $('groupName').value.trim();
    if (!name) return;
    if (!state.loggedIn || !state.ws) { showNotice('You are offline. Try again when you are connected.'); return; }
    state.ws.send(state.codec.encode({ type: 'group_join', group: name }));
    $('groupName').value = '';
  });

  $('backBtn').addEventListener('click', () => {
    state.current = null;
    $('chatView').classList.remove('show-chat');
    renderAll();
  });

  // Phones sleep and lose Wi-Fi. When the network or the page comes back, reconnect at once.
  window.addEventListener('online', reconnectNow);
  window.addEventListener('offline', () => updateStatus('offline'));
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && state.wantConnection) {
      if (!state.ws || state.ws.readyState !== WebSocket.OPEN) reconnectNow();
    }
  });
  window.addEventListener('pagehide', saveUserState);

  const session = readJSON(SESSION_KEY, null);
  if (session && session.username && session.token) {
    $('protocolSelect').value = session.protocol === 'text' ? 'text' : 'json';
    resumeSession(session);
  } else {
    showLogin('');
  }
}

init();
