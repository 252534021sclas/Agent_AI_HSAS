(function () {
  function esc(v) {
    return String(v || '').replace(/[&<>\"']/g, function (m) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[m];
    });
  }

  function ts() {
    return new Date().toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit', hour12:true });
  }

  function normalizeDateTimeDisplay(value) {
    var raw = String(value == null ? '' : value).trim();
    if (!raw) return raw;
    var dt = raw.match(/^(\d{4})-(\d{2})-(\d{2})[ T]([01]?\d|2[0-3]):([0-5]\d)(?::[0-5]\d)?$/);
    if (dt) return dt[3]+'/'+dt[2]+'/'+dt[1]+' '+normalizeDateTimeDisplay(dt[4]+':'+dt[5]);
    var d = raw.match(/^(\d{4})-(\d{2})-(\d{2})$/);
    if (d) return d[3]+'/'+d[2]+'/'+d[1];
    var t = raw.match(/^([01]?\d|2[0-3]):([0-5]\d)(?::[0-5]\d)?$/);
    if (t) return String(+t[1]%12||12).padStart(2,'0')+':'+t[2]+(+t[1]>=12?' PM':' AM');
    return raw;
  }

  function tableNode(table) {
    var cols = (table && table.columns) || [];
    var rows = (table && table.rows) || [];
    if (cols.length < 2 || !rows.length) return null;

    var wrap = document.createElement('div');
    wrap.className = 'overflow-x-auto border border-slate-200 rounded-lg bg-white';

    var t = document.createElement('table');
    t.className = 'min-w-full text-xs';

    var thead = document.createElement('thead');
    thead.className = 'bg-slate-100 text-slate-700';
    thead.innerHTML = '<tr>' + cols.map(function (c) {
      return '<th class="px-2 py-2 text-left break-words">' + esc(c) + '</th>';
    }).join('') + '</tr>';

    var tbody = document.createElement('tbody');
    tbody.className = 'divide-y divide-slate-100';
    function cellHtml(col, value) {
      var colKey = String(col || '').toLowerCase();
      var raw = String(value == null ? '' : value).trim();
      var isDownloadCol = colKey.indexOf('download') !== -1;
      var safeReportUrl = /^\/static\/reports\/[a-zA-Z0-9._\-]+$/i.test(raw) || /^\/report\/download\/\d+$/i.test(raw) || /^\/reports\/\d+\/download$/i.test(raw);
      var looksLikeWindowsPath = /^[a-zA-Z]:\\/.test(raw) || raw.indexOf('C:\\') === 0;
      var hasStaticReportsPath = /static[\\\/]reports[\\\/]/i.test(raw);
      if (isDownloadCol) {
        if (safeReportUrl) {
          return '<a class="inline-flex items-center px-2 py-1 rounded bg-blue-50 text-blue-700 border border-blue-200" href="' + esc(raw) + '" target="_blank" rel="noopener noreferrer">Download Report</a>';
        }
        if (looksLikeWindowsPath || hasStaticReportsPath) {
          var normalizedFile = raw.split(/[\\/]/).pop();
          if (normalizedFile) {
            var fallbackUrl = '/static/reports/' + encodeURIComponent(normalizedFile);
            return '<a class="inline-flex items-center px-2 py-1 rounded bg-blue-50 text-blue-700 border border-blue-200" href="' + esc(fallbackUrl) + '" target="_blank" rel="noopener noreferrer">Download Report</a>';
          }
          return 'Report is not ready yet. Please check later.';
        }
        if (!raw || raw === '-') {
          return 'Report is not ready yet. Please check later.';
        }
      }
      if (looksLikeWindowsPath || hasStaticReportsPath) {
        return 'Report is not ready yet. Please check later.';
      }
      if (safeReportUrl) {
        return '<a class="inline-flex items-center px-2 py-1 rounded bg-blue-50 text-blue-700 border border-blue-200" href="' + esc(raw) + '" target="_blank" rel="noopener noreferrer">Download Report</a>';
      }
      return esc(normalizeDateTimeDisplay(raw));
    }
    tbody.innerHTML = rows.map(function (r) {
      return '<tr>' + r.map(function (c, idx) {
        return '<td class="px-2 py-2 align-top whitespace-normal break-words">' + cellHtml(cols[idx], c) + '</td>';
      }).join('') + '</tr>';
    }).join('');

    t.appendChild(thead);
    t.appendChild(tbody);
    wrap.appendChild(t);
    return wrap;
  }

  function bubble(box, text, isUser, table) {
    var row = document.createElement('div');
    row.className = isUser ? 'flex justify-end' : 'flex justify-start';

    var card = document.createElement('div');
    card.className = (isUser ? 'bg-blue-600 text-white' : 'bg-slate-100 text-slate-800 border border-slate-200') + ' max-w-[92%] rounded-2xl px-3 py-2 text-sm break-words';

    var textDiv = document.createElement('div');
    textDiv.innerHTML = esc(text).replace(/\n/g, '<br>');
    card.appendChild(textDiv);

    if (!isUser && table) {
      var tn = tableNode(table);
      if (tn) {
        var mt = document.createElement('div');
        mt.className = 'mt-2';
        mt.appendChild(tn);
        card.appendChild(mt);
      }
    }

    var stamp = document.createElement('div');
    stamp.className = (isUser ? 'text-blue-100' : 'text-slate-500') + ' text-[10px] mt-1';
    stamp.textContent = ts();
    card.appendChild(stamp);

    row.appendChild(card);
    HSASChat.bind(box).append(row, isUser);
  }

  function typing(box) {
    var row = document.createElement('div');
    row.className = 'flex justify-start';
    row.id = 'std-chat-typing';
    row.innerHTML = '<div class="bg-slate-100 text-slate-500 border border-slate-200 rounded-2xl px-3 py-2 text-sm">Assistant is typing...</div>';
    HSASChat.bind(box).append(row);
  }

  function removeTyping(box) {
    var t = box.querySelector('#std-chat-typing');
    if (t) t.remove();
  }

  function roleEndpoint(role) {
    return {
      patient: '/chat/patient',
      doctor: '/chat/doctor',
      admin: '/chat/admin',
      lab: '/chat/lab',
      patient_flow: '/chat/patient-flow',
      diagnostic: '/chat/diagnostic'
    }[role] || '/api/role-chatbot';
  }

  function setSendingState(send, isSending) {
    if (!send) return;
    if (!send.dataset.defaultLabel) {
      send.dataset.defaultLabel = send.innerHTML;
    }
    send.disabled = isSending;
    send.setAttribute('aria-busy', isSending ? 'true' : 'false');
    send.classList.toggle('opacity-60', isSending);
    send.classList.toggle('cursor-not-allowed', isSending);
    send.innerHTML = isSending ? '<span class="inline-flex items-center gap-1"><span class="animate-pulse">...</span><span>Sending</span></span>' : send.dataset.defaultLabel;
  }

  function renderQuickActions(container, actions, onClick) {
    if (!container) return [];
    container.innerHTML = '';
    var list = Array.isArray(actions) ? actions : [];
    var buttons = [];
    list.forEach(function (action) {
      var label = (action && action.label) ? String(action.label) : '';
      if (!label) return;
      var prompt = (action && action.prompt) ? String(action.prompt) : label;
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'rounded-full px-3 py-1.5 text-xs border border-blue-200 bg-blue-50 text-blue-700 hover:bg-blue-100 transition-colors disabled:opacity-60 disabled:cursor-not-allowed';
      btn.textContent = label;
      btn.setAttribute('data-chat-prompt', prompt);
      btn.addEventListener('click', function (e) {
        e.preventDefault();
        onClick(prompt);
      });
      container.appendChild(btn);
      buttons.push(btn);
    });
    return buttons;
  }

  window.initRoleChatWidget = function initRoleChatWidget(config) {
    var box = document.querySelector(config.messages);
    var input = document.querySelector(config.input);
    var send = document.querySelector(config.send);
    var quickContainer = config.quickContainer ? document.querySelector(config.quickContainer) : null;
    if (!box || !input || !send) return;

    if (send.dataset.chatBound === '1') return;
    send.dataset.chatBound = '1';

    var endpoint = config.endpoint || roleEndpoint(config.role || 'patient');
    var inFlight = false;
    var pending = null;
    var confirmation = null;
    var lastPatientResponseId = null;

    var quickButtons = [];
    var parentForm = input.closest('form') || send.closest('form');

    if (!send.getAttribute('type')) {
      send.setAttribute('type', 'button');
    }

    async function submit(text, fromEnter) {
      if (inFlight) return;
      var raw = String(text != null ? text : (input.value || ''));
      var message = raw.trim();
      if (!message) return;

      inFlight = true;
      if(!pending || pending.message!==message){
        var bytes=crypto.getRandomValues(new Uint8Array(16));
        pending={message:message,confirmation:confirmation,request_id:Array.from(bytes,b=>b.toString(16).padStart(2,'0')).join('')};
      }
      if(text==null)input.value='';
      setSendingState(send, true);
      quickButtons.forEach(function (btn) { btn.disabled = true; });
      bubble(box, message, true);
      typing(box);

      try {
        var res = await fetch(endpoint, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'Accept': 'application/json' },
          body: JSON.stringify(pending)
        });

        var contentType = (res.headers && res.headers.get) ? (res.headers.get('content-type') || '') : '';
        if (contentType.toLowerCase().indexOf('application/json') === -1) {
          var rawText = '';
          try { rawText = await res.text(); } catch (readErr) {}
          bubble(box, 'Server returned invalid response format.', false);
          return;
        }

        var data;
        try {
          data = await res.json();
        } catch (e) {
          throw new Error('Server returned invalid response format.');
        }

        if(res.status===401){bubble(box,'Your session expired. Please log in again.',false);return;}
        if (!res.ok || data.success===false) {
          bubble(box, (data && (data.reply || data.message)) || 'Unable to process request.', false);
          return;
        }

        if ((config.role || '').toLowerCase() === 'patient') {
          if (data.response_id && data.response_id === lastPatientResponseId) return;
          lastPatientResponseId = data.response_id;
        }

        pending=null;
        confirmation=data.confirmation||null;
        bubble(box, data.reply || data.message || 'Completed.', false, data.table);
        if (data.updated_dashboard && typeof config.onUpdated === 'function') {
          config.onUpdated(data);
        }
      } catch (e) {
        bubble(box, 'Connection interrupted. Retry the same message to check the result.', false);
      } finally {
        removeTyping(box);
        inFlight = false;
        setSendingState(send, false);
        quickButtons.forEach(function (btn) { btn.disabled = false; });
      }
    }

    send.addEventListener('click', function (e) {
      e.preventDefault();
      e.stopImmediatePropagation();
      submit();
    }, true);

    input.addEventListener('keydown', function (e) {
      if (e.key !== 'Enter'||e.isComposing||e.keyCode===229||e.repeat) return;
      var isMultiline = input.tagName === 'TEXTAREA';
      if (isMultiline && e.shiftKey) {
        return;
      }
      e.preventDefault();
      e.stopImmediatePropagation();
      submit(null, true);
    }, true);

    if (parentForm && parentForm.dataset.chatFormBound !== '1') {
      parentForm.dataset.chatFormBound = '1';
      parentForm.addEventListener('submit', function (e) {
        e.preventDefault();
        e.stopImmediatePropagation();
        submit();
      }, true);
    }

    if (config.welcome) {
      bubble(box, config.welcome, false);
    }

    if (quickContainer) {
      quickButtons = renderQuickActions(quickContainer, config.quickActions || [], function (prompt) {
        submit(prompt);
      });
    }

    if ((config.role || '').toLowerCase() === 'patient') {
      window.sendPatientMessage = function (messageText) {
        return submit(messageText);
      };
    }

    HSASChat.bind(box);
  };
})();