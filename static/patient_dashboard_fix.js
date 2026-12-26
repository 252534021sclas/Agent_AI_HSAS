(function () {
  var selectedDoctor = null;
  var selectedDoctorKey = 'patient_selected_doctor';

  function $(id) { return document.getElementById(id); }

  function esc(v) {
    return String(v == null ? '' : v)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/\"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function setPrescriptionMsg(msg, ok) {
    var el = $('prescriptionMessage');
    if (!el) return;
    el.textContent = msg || '';
    el.className = 'text-sm mb-2 ' + (ok ? 'text-emerald-700' : 'text-rose-700');
  }

  function readSelectedDoctor() {
    try {
      var raw = sessionStorage.getItem(selectedDoctorKey);
      if (!raw) return null;
      return JSON.parse(raw);
    } catch (e) {
      return null;
    }
  }

  function persistSelectedDoctor() {
    if (selectedDoctor) {
      sessionStorage.setItem(selectedDoctorKey, JSON.stringify(selectedDoctor));
    } else {
      sessionStorage.removeItem(selectedDoctorKey);
    }
  }

  function renderSelectedDoctorPanel() {
    var panel = $('selectedDoctorPanel');
    if (!panel) return;
    if (!selectedDoctor) {
      panel.className = 'mb-3 p-3 rounded-lg border border-slate-200 bg-slate-50 text-sm text-slate-700';
      panel.innerHTML = 'Please select a doctor from the doctor table first.';
      return;
    }
    panel.className = 'mb-3 p-3 rounded-lg border border-blue-200 bg-blue-50 text-sm text-blue-900';
    panel.innerHTML =
      '<div><strong>Selected Doctor</strong></div>' +
      '<div class="grid grid-cols-1 md:grid-cols-2 gap-1 mt-1">' +
      '<div><strong>doctor_id:</strong> ' + esc(selectedDoctor.id) + '</div>' +
      '<div><strong>doctor_name:</strong> ' + esc(selectedDoctor.full_name) + '</div>' +
      '<div><strong>department:</strong> ' + esc(selectedDoctor.department || '-') + '</div>' +
      '<div><strong>specialization:</strong> ' + esc(selectedDoctor.specialization || '-') + '</div>' +
      '</div>';
  }

  function renderDoctorResultsTable(data) {
    var host = $('findDoctorsResults');
    if (!host) return;

    var exact = (data && data.exact_matches) || [];
    var near = (data && data.nearest_matches) || [];
    var rows = (exact.length ? exact : near).slice(0, 20);
    if (!rows.length) {
      host.innerHTML = '<p class="text-slate-500">No matching doctors found for the selected criteria.</p>';
      return;
    }

    var html = '' +
      '<div class="border border-slate-200 rounded-xl overflow-hidden">' +
      '<div class="overflow-x-auto max-h-80 thin-scroll">' +
      '<table class="w-full text-sm">' +
      '<thead class="bg-slate-100 sticky top-0 z-10">' +
      '<tr>' +
      '<th class="text-left p-2">Select</th>' +
      '<th class="text-left p-2">Doctor ID</th>' +
      '<th class="text-left p-2">Doctor</th>' +
      '<th class="text-left p-2">Department</th>' +
      '<th class="text-left p-2">Specialization</th>' +
      '<th class="text-left p-2">Shift</th>' +
      '<th class="text-left p-2">Available Slots</th>' +
      '</tr></thead><tbody>';

    rows.forEach(function (item, idx) {
      var d = item.doctor || {};
      var slots = (item.slots || []).map(function (s) { return s.slot_time; }).slice(0, 4).join(', ');
      var active = selectedDoctor && Number(selectedDoctor.id) === Number(d.id);
      html +=
        '<tr class="border-b cursor-pointer ' + (active ? 'bg-blue-50' : '') + '" data-doctor-row="1" data-index="' + idx + '">' +
        '<td class="p-2"><button type="button" class="px-2 py-1 text-xs rounded ' + (active ? 'bg-blue-600 text-white' : 'bg-slate-100') + '" data-doctor-select="' + idx + '">' + (active ? 'Selected' : 'Select') + '</button></td>' +
        '<td class="p-2">' + esc(d.id) + '</td>' +
        '<td class="p-2">' + esc(d.full_name) + '</td>' +
        '<td class="p-2">' + esc(d.department || '-') + '</td>' +
        '<td class="p-2">' + esc(d.specialization || '-') + '</td>' +
        '<td class="p-2">' + esc(d.shift || d.schedule || '-') + '</td>' +
        '<td class="p-2">' + esc(slots || '-') + '</td>' +
        '</tr>';
    });

    html += '</tbody></table></div></div>';
    host.innerHTML = html;

    host.querySelectorAll('[data-doctor-select]').forEach(function (btn) {
      btn.addEventListener('click', function (e) {
        e.preventDefault();
        var idx = Number(btn.getAttribute('data-doctor-select'));
        var row = rows[idx];
        if (!row || !row.doctor) return;
        selectedDoctor = row.doctor;
        persistSelectedDoctor();
        renderSelectedDoctorPanel();
        renderDoctorResultsTable(data);
        setPrescriptionMsg('Doctor selected. Click "My Prescription" to load prescriptions.', true);
      });
    });
  }

  async function api(url, opts) {
    var r = await fetch(url, opts);
    var d = await r.json();
    if (!r.ok) {
      throw new Error((d && (d.message || d.reply)) || 'Request failed');
    }
    return d;
  }

  async function findDoctors() {
    var qs = new URLSearchParams({
      department: ($('findDepartment') && $('findDepartment').value.trim()) || '',
      specialization: ($('findSpecialization') && $('findSpecialization').value.trim()) || '',
      doctor_name: ($('findDoctorName') && $('findDoctorName').value.trim()) || '',
      symptoms: ($('findSymptoms') && $('findSymptoms').value.trim()) || '',
      date: ($('findDate') && $('findDate').value) || '',
      time: ($('findTime') && $('findTime').value.trim()) || '',
      part_of_day: ($('findPartOfDay') && $('findPartOfDay').value) || ''
    });

    var host = $('findDoctorsResults');
    if (host) host.innerHTML = '<p class="text-slate-500">Loading doctors...</p>';

    try {
      var data = await api('/api/patient/find-doctors?' + qs.toString());
      renderDoctorResultsTable(data);
    } catch (e) {
      if (host) host.innerHTML = '<p class="text-rose-600">' + esc(e.message || 'Unable to load doctors.') + '</p>';
    }
  }

  function downloadPrescriptionText(row) {
    if (row && row.id) window.location.assign('/api/patient/prescriptions/' + encodeURIComponent(row.id) + '/download');
  }

  async function loadPrescriptions() {
    var tbody = $('prescriptionsTable');
    if (!tbody) return;
    if (!selectedDoctor || !selectedDoctor.id) {
      tbody.innerHTML = '<tr><td colspan="8" class="p-3 text-rose-600">Please select a doctor from the table first.</td></tr>';
      setPrescriptionMsg('Please select a doctor from the table first.', false);
      renderSelectedDoctorPanel();
      return;
    }

    tbody.innerHTML = '<tr><td colspan="8" class="p-3 text-slate-500">Loading prescriptions...</td></tr>';
    setPrescriptionMsg('', true);

    try {
      var data = await api('/api/patient/prescriptions?doctor_id=' + encodeURIComponent(String(selectedDoctor.id)));
      var rows = data.prescriptions || [];
      if (!rows.length) {
        tbody.innerHTML = '<tr><td colspan="8" class="p-3 text-slate-500">No prescription found for this doctor.</td></tr>';
        setPrescriptionMsg('No prescription found for this doctor.', false);
        return;
      }

      tbody.innerHTML = rows.map(function (r) {
        return '<tr class="border-b">' +
          '<td class="p-2">' + esc(r.medicine_name || '-') + '</td>' +
          '<td class="p-2">' + esc(r.dosage || '-') + '</td>' +
          '<td class="p-2">' + esc(r.frequency || r.schedule || '-') + '</td>' +
          '<td class="p-2">' + esc((r.duration_days != null ? r.duration_days : '-') + ' day(s)') + '</td>' +
          '<td class="p-2">' + esc(r.timing || '-') + '</td>' +
          '<td class="p-2">' + esc(r.instructions || '-') + '</td>' +
          '<td class="p-2">' + esc(r.prescribed_date || r.start_date || '-') + '</td>' +
          '<td class="p-2"><button type="button" class="px-2 py-1 text-xs rounded bg-slate-100 mr-1" data-rx-view="' + esc(r.id) + '">View</button><button type="button" class="px-2 py-1 text-xs rounded bg-blue-100 text-blue-700" data-rx-download="' + esc(r.id) + '">Download</button></td>' +
          '</tr>';
      }).join('');

      tbody.querySelectorAll('[data-rx-view]').forEach(function (btn) {
        btn.addEventListener('click', function () {
          var id = btn.getAttribute('data-rx-view');
          var row = rows.find(function (x) { return String(x.id) === String(id); });
          if (!row) return;
          alert('Medicine: ' + (row.medicine_name || '-') + '\nDosage: ' + (row.dosage || '-') + '\nFrequency: ' + (row.frequency || row.schedule || '-') + '\nDuration: ' + (row.duration_days || '-') + ' day(s)\nTiming: ' + (row.timing || '-') + '\nInstructions: ' + (row.instructions || '-') + '\nPrescribed Date: ' + (row.prescribed_date || row.start_date || '-'));
        });
      });
      tbody.querySelectorAll('[data-rx-download]').forEach(function (btn) {
        btn.addEventListener('click', function () {
          var id = btn.getAttribute('data-rx-download');
          var row = rows.find(function (x) { return String(x.id) === String(id); });
          if (!row) return;
          downloadPrescriptionText(row);
        });
      });

      setPrescriptionMsg('Loaded prescriptions for selected doctor.', true);
    } catch (e) {
      tbody.innerHTML = '<tr><td colspan="8" class="p-3 text-rose-600">' + esc(e.message || 'Unable to load prescriptions.') + '</td></tr>';
      setPrescriptionMsg(e.message || 'Unable to load prescriptions.', false);
    }
  }

  function scrollToElement(id) {
    var el = $(id);
    if (el && el.scrollIntoView) {
      el.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
  }

  function bindQuickIntentOverrides() {
    document.addEventListener('click', function (e) {
      var btn = e.target.closest('.quick-intent');
      if (!btn) return;
      var intent = String(btn.getAttribute('data-intent') || '').toLowerCase();
      if (intent.indexOf('prescription') !== -1) {
        e.preventDefault();
        e.stopImmediatePropagation();
        loadPrescriptions();
        scrollToElement('prescriptionsTable');
        return;
      }
      if (intent.indexOf('medical history') !== -1) {
        e.preventDefault();
        e.stopImmediatePropagation();
        if (typeof window.loadRecords === 'function') {
          window.loadRecords();
          scrollToElement('recordsTable');
        }
        return;
      }
      if (intent.indexOf('my reports') !== -1) {
        e.preventDefault();
        e.stopImmediatePropagation();
        if (typeof window.loadReports === 'function') {
          window.loadReports();
          scrollToElement('reportsTable');
        }
        return;
      }
      if (intent.indexOf('my appointments') !== -1) {
        e.preventDefault();
        e.stopImmediatePropagation();
        if (typeof window.loadAppointments === 'function') {
          window.loadAppointments();
          scrollToElement('appointmentsTable');
        }
      }
    }, true);
  }

  function wireDoctorSearchButton() {
    var btn = $('findDoctorsBtn');
    if (!btn) return;
    var clone = btn.cloneNode(true);
    btn.parentNode.replaceChild(clone, btn);
    clone.addEventListener('click', function (e) {
      e.preventDefault();
      findDoctors();
    });
  }

  function init() {
    selectedDoctor = readSelectedDoctor();
    renderSelectedDoctorPanel();
    wireDoctorSearchButton();
    bindQuickIntentOverrides();

    window.findDoctors = findDoctors;
    window.loadPrescriptions = loadPrescriptions;
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
