const overlay = document.getElementById('profile-overlay');
const profileBtn = document.getElementById('profile-btn');
const closeBtn = document.getElementById('profile-close');
const modalSubtitle = document.getElementById('modal-subtitle');
const toast = document.getElementById('toast-token');

let isLoading = false;
let profileLoaded = false;

function showToast(msg) {
  toast.textContent = msg;
  toast.classList.add('show');
  setTimeout(() => toast.classList.remove('show'), 2200);
}

async function fetchProfileData() {
  if (isLoading) return;
  isLoading = true;
  // Первый запрос: текстовые поля карточки показываются плашками скелетона.
  // Повторные открытия обновляют данные молча, без мигания.
  if (!profileLoaded) overlay.classList.add('is-sk');

  try {
    const res = await fetch('/api/profile/me', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ action: 'get_profile' })
    });
    if (!res.ok) throw new Error('not ok');
    const data = await res.json();
    console.log(data)
    applyProfileData(data);
    profileLoaded = true;
  } catch {
    modalSubtitle.textContent = 'локальные данные';
    applyProfileData(null);
  } finally {
    isLoading = false;
    overlay.classList.remove('is-sk');
  }
}

const MONTHS_RU = {
    1: "января", 2: "февраля", 3: "марта", 4: "апреля",
    5: "мая", 6: "июня", 7: "июля", 8: "августа",
    9: "сентября", 10: "октября", 11: "ноября", 12: "декабря"
};

const getJoinDateFormatted = (dateStringOrObject) => {
    const date = dateStringOrObject ? new Date(dateStringOrObject) : new Date();

    // Проверка на валидность даты
    if (isNaN(date.getTime())) return '';

    const monthIndex = date.getMonth() + 1; // getMonth() возвращает 0-11
    const year = date.getFullYear();

    const monthName = MONTHS_RU[monthIndex] || 'месяц';

    return `${monthName} ${year}`;
};

function applyProfileData(data) {
  const username = data?.username || 'pascha';
  const name = data?.name || 'Павел';
  // const plan = data?.plan || 'Free';
  const joined = data?.joined || getJoinDateFormatted();
  const stats = data?.stats || {chats: 247, search: 89, saved: 34};

  document.getElementById('modal-avatar').childNodes[0].nodeValue = username[0].toUpperCase();
  if (!window.ProfileNick?.apply(username, data?.display_name, !!data)) {
    document.getElementById('modal-username').textContent = username;
  }
  document.getElementById('modal-name').textContent = name;
  // document.getElementById('modal-plan').textContent = plan;
  document.getElementById('modal-joined').textContent = 'с ' + joined;
  modalSubtitle.textContent = '@' + username;

  setRequestsChip(stats.agent_requests);
  // уровень только по реальным данным, не по заглушке
  if (data && window.UserLevel) window.UserLevel.apply(data?.stats?.agent_requests);

  // Рендер тулзов
  const tools = data?.stats?.tools || [];
  renderToolBars(tools);
}

// «20 запросов» чипом в карточке профиля (вместо отдельного блока статистики)
function pluralRequests(n) {
  const a = n % 10, b = n % 100;
  if (a === 1 && b !== 11) return 'запрос';
  if (a >= 2 && a <= 4 && (b < 10 || b >= 20)) return 'запроса';
  return 'запросов';
}

function setRequestsChip(value) {
  const chip = document.getElementById('modal-requests');
  if (!chip) return;
  const n = Number(value);
  chip.textContent = Number.isFinite(n) && n >= 0 ? `${n} ${pluralRequests(n)}` : '';
}

// Разделы профиля: слева меню (на мобиле — ряд иконок), справа открыт один раздел.
function selectProfileSection(key, focus) {
  const tabs = [...document.querySelectorAll('#profile-nav .pp-nav-i')];
  if (!tabs.some(t => t.dataset.pp === key)) key = 'me';
  tabs.forEach(t => {
    const on = t.dataset.pp === key;
    t.classList.toggle('on', on);
    t.setAttribute('aria-selected', on ? 'true' : 'false');
    t.tabIndex = on ? 0 : -1;
    if (on && focus) t.focus();
  });
  document.querySelectorAll('#profile-panel .pp-sec').forEach(s => {
    const on = s.dataset.pp === key;
    s.classList.toggle('on', on);
    s.hidden = !on;
  });
  const body = document.querySelector('#profile-panel .profile-body');
  if (body) body.scrollTop = 0;
}

window.selectProfileSection = selectProfileSection;

(function wireProfileNav() {
  const nav = document.getElementById('profile-nav');
  if (!nav) return;
  nav.addEventListener('click', (e) => {
    const b = e.target.closest('.pp-nav-i');
    if (b) selectProfileSection(b.dataset.pp);
  });
  nav.addEventListener('keydown', (e) => {
    const keys = { ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1 };
    if (!(e.key in keys) && e.key !== 'Home' && e.key !== 'End') return;
    const tabs = [...nav.querySelectorAll('.pp-nav-i')];
    const i = tabs.findIndex(t => t.classList.contains('on'));
    let j = e.key === 'Home' ? 0 : e.key === 'End' ? tabs.length - 1 : (i + keys[e.key] + tabs.length) % tabs.length;
    e.preventDefault();
    selectProfileSection(tabs[j].dataset.pp, true);
  });
})();

function renderToolBars(tools) {
  const barList = document.querySelector(".bar-list");
  if (!barList || !tools.length) return;

  // Максимум для нормализации ширины баров
  const maxCount = Math.max(...tools.map(t => t.count));

  // Цвета чередуем — синий/зелёный
  const colors = ["", "green"];

  barList.innerHTML = tools.map((t, i) => {
    const widthPct = Math.round((t.count / maxCount) * 100);
    const colorClass = colors[i % 2];
    return `
      <div class="bar-item">
        <span class="bar-item-label">${t.tool}</span>
        <div class="bar-track">
          <div class="bar-fill ${colorClass}" style="width:${widthPct}%"></div>
        </div>
        <span class="bar-count">${t.count}</span>
      </div>
    `;
  }).join("");
}

function openProfile(section = 'me') {
  selectProfileSection(section);
  overlay.classList.add('active');
  document.body.style.overflow = 'hidden';
  fetchProfileData();
}

function closeProfile() {
  overlay.classList.add('closing');
  setTimeout(() => {
    overlay.classList.remove('active', 'closing');
    document.body.style.overflow = '';
  }, 300);
}

document.addEventListener('click', async (e) => {
  if (e.target.closest('#profile-btn')) openProfile();
  if (e.target.closest('#profile-close')) closeProfile();
  // Помощь теперь в шапке профиля: профиль уступает место руководству.
  if (e.target.closest('#open-help') && overlay.classList.contains('active')) closeProfile();
  if (e.target === overlay) closeProfile();

  if (e.target.closest('#logout-btn')) {
    if (confirm('Выйти из приложения?')) {
      localStorage.removeItem('scholar_api_token');
      showToast('Выход...');
      setTimeout(() => {
          const isSigma = document.body?.dataset?.gateway === 'sigma' || /(?:^|\.)cds\.|sigma/i.test(location.hostname);
          if (isSigma) {
              const form = document.createElement('form');
              form.method = 'POST';
              form.action = '/logout-web';
              document.body.appendChild(form);
              form.submit();
          } else {
              window.location.href = 'https://uva-advanced.ru';
          }
      }, 800);
    }
  }

});

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && overlay.classList.contains('active')) closeProfile();
});
window.openProfileSection = (section) => openProfile(section);
