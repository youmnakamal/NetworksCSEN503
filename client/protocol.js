/*
 * client/protocol.js   (owner: Person 4)
 *
 * The phone-side twin of server/protocols.py.
 * It turns a message object into the text that is sent over the WebSocket
 * (encode) and turns text received from the server back into an object (decode).
 *
 *   Protocols.get('json')  -> JSON protocol
 *   Protocols.get('text')  -> our custom TEXT protocol (SEND|id|to|text ...)
 *
 * The tables below MUST match protocols.py exactly.
 */
(function (root) {
  'use strict';

  // type -> [COMMAND, [[field, kind], ...]]
  const CLIENT_TO_SERVER = {
    register:   ['REG',   [['username', 'str'], ['password', 'str']]],
    login:      ['LOGIN', [['username', 'str'], ['password', 'str'], ['token', 'str'], ['since', 'int']]],
    chat:       ['SEND',  [['id', 'str'], ['to', 'str'], ['text', 'str']]],
    group_join: ['GJOIN', [['group', 'str']]],
    group_chat: ['GSEND', [['id', 'str'], ['group', 'str'], ['text', 'str']]],
  };

  const SERVER_TO_CLIENT = {
    login_ok:     ['OK',      [['username', 'str'], ['token', 'str']]],
    error:        ['ERR',     [['error', 'str'], ['id', 'str']]],
    user_list:    ['USERS',   [['users', 'list'], ['online', 'list'], ['groups', 'groups']]],
    chat:         ['CHAT',    [['mid', 'int'], ['id', 'str'], ['from', 'str'], ['to', 'str'], ['ts', 'float'], ['text', 'str']]],
    group_chat:   ['GCHAT',   [['mid', 'int'], ['id', 'str'], ['from', 'str'], ['group', 'str'], ['ts', 'float'], ['text', 'str']]],
    ack:          ['ACK',     [['id', 'str'], ['mid', 'int'], ['delivered', 'int'], ['duplicate', 'bool']]],
    group_joined: ['GJOINED', [['group', 'str'], ['members', 'list']]],
    synced:       ['SYNCED',  [['count', 'int']]],
  };

  // COMMAND -> [type, fields]  (used when decoding what the server sent)
  const REVERSE_SERVER = {};
  for (const [type, [code, fields]] of Object.entries(SERVER_TO_CLIENT)) {
    REVERSE_SERVER[code] = [type, fields];
  }

  const DEFAULTS = { str: '', int: 0, float: 0, bool: false, list: [], groups: {} };

  // Escaping:  \ -> \\    | -> \p    newline -> \n    return -> \r
  function escapeText(s) {
    return s.replace(/\\/g, '\\\\').replace(/\|/g, '\\p').replace(/\n/g, '\\n').replace(/\r/g, '\\r');
  }

  function unescapeText(s) {
    const map = { '\\': '\\', p: '|', n: '\n', r: '\r' };
    let out = '';
    for (let i = 0; i < s.length; i++) {
      if (s[i] === '\\' && i + 1 < s.length) {
        const next = s[i + 1];
        out += Object.prototype.hasOwnProperty.call(map, next) ? map[next] : next;
        i++;
      } else {
        out += s[i];
      }
    }
    return out;
  }

  function valueToText(value, kind) {
    if (value === undefined || value === null) value = DEFAULTS[kind];
    switch (kind) {
      case 'str': return escapeText(String(value));
      case 'int': return String(Math.trunc(Number(value)) || 0);
      case 'float': return String(Number(value) || 0);
      case 'bool': return value ? '1' : '0';
      case 'list': return escapeText(value.join(','));
      case 'groups':
        return escapeText(Object.entries(value).map(([name, members]) => name + ':' + members.join(',')).join(';'));
      default: throw new Error('Unknown field kind ' + kind);
    }
  }

  function textToValue(text, kind) {
    switch (kind) {
      case 'str': return unescapeText(text);
      case 'int': return text ? parseInt(text, 10) : 0;
      case 'float': return text ? parseFloat(text) : 0;
      case 'bool': return text === '1';
      case 'list': { const plain = unescapeText(text); return plain ? plain.split(',') : []; }
      case 'groups': {
        const groups = {};
        for (const part of unescapeText(text).split(';')) {
          if (!part) continue;
          const at = part.indexOf(':');
          const name = at === -1 ? part : part.slice(0, at);
          const members = at === -1 ? '' : part.slice(at + 1);
          groups[name] = members ? members.split(',') : [];
        }
        return groups;
      }
      default: throw new Error('Unknown field kind ' + kind);
    }
  }

  // ---------------------------------------------------------------- JSON protocol
  const jsonCodec = {
    name: 'json',
    encode(msg) { return JSON.stringify(msg); },
    decode(raw) {
      const msg = JSON.parse(raw);
      if (!msg || typeof msg !== 'object' || typeof msg.type !== 'string') {
        throw new Error('Bad JSON message');
      }
      return msg;
    },
  };

  // ---------------------------------------------------------------- TEXT protocol
  const textCodec = {
    name: 'text',
    encode(msg) {
      const entry = CLIENT_TO_SERVER[msg.type];
      if (!entry) throw new Error('The TEXT protocol has no message type ' + msg.type);
      const [code, fields] = entry;
      return [code].concat(fields.map(([name, kind]) => valueToText(msg[name], kind))).join('|');
    },
    decode(raw) {
      const parts = String(raw).split('|');
      const entry = REVERSE_SERVER[parts[0]];
      if (!entry) throw new Error('Unknown command ' + parts[0]);
      const [type, fields] = entry;
      if (parts.length - 1 !== fields.length) {
        throw new Error(parts[0] + ' needs ' + fields.length + ' fields but got ' + (parts.length - 1));
      }
      const msg = { type };
      fields.forEach(([name, kind], i) => { msg[name] = textToValue(parts[i + 1], kind); });
      return msg;
    },
  };

  const codecs = { json: jsonCodec, text: textCodec };

  root.Protocols = {
    get(name) { return codecs[name] || codecs.json; },
    json: jsonCodec,
    text: textCodec,
  };

  if (typeof module !== 'undefined' && module.exports) module.exports = root.Protocols;
})(typeof window !== 'undefined' ? window : globalThis);
