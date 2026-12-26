// Only this packaged connection screen has access to the Capacitor bridge.
const form = document.querySelector('form');
const host = document.querySelector('#server');
const staff = document.querySelector('#staff');
host.value = localStorage.getItem('hsas-server') || '';
staff.checked = localStorage.getItem('hsas-staff') === '1';
async function connect() {
  const button = form.querySelector('button');
  const error = document.querySelector('#error');
  button.disabled = true;
  error.textContent = '';
  try {
    const target = new URL(host.value.trim());
    if (target.protocol !== 'https:' || target.username || target.password ||
        target.pathname !== '/' || target.search || target.hash || target.hostname === 'localhost')
      throw Error('Enter the hospital HTTPS address without a path.');
    localStorage.setItem('hsas-server', target.origin);
    localStorage.setItem('hsas-staff', staff.checked ? '1' : '0');
    target.pathname = '/login';
    if (staff.checked) target.search = '?staff=1';
    if (window.Capacitor?.isNativePlatform()) {
      await window.Capacitor.Plugins.Hospital.open({url:target.href});
    } else {
      location.assign(target.href);
    }
  } catch (e) {
    error.textContent = e.message || 'Check the hospital address and try again.';
  } finally {
    button.disabled = false;
  }
}
form.addEventListener('submit', event => { event.preventDefault(); connect(); });
if (host.value) connect();
