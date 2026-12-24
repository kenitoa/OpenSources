// Official Face Landmarker index order. Slot 0 is the unused neutral coefficient.
const names = [
  '', '왼쪽 눈썹 내리기', '오른쪽 눈썹 내리기', '미간 올리기', '왼쪽 눈썹 끝 올리기', '오른쪽 눈썹 끝 올리기',
  '볼 부풀리기', '왼쪽 볼 올리기', '오른쪽 볼 올리기',
  '왼눈 감기', '오른눈 감기', '왼눈 아래 보기', '오른눈 아래 보기', '왼눈 안쪽 보기', '오른눈 안쪽 보기',
  '왼눈 바깥쪽 보기', '오른눈 바깥쪽 보기', '왼눈 위 보기', '오른눈 위 보기', '왼눈 찡그리기', '오른눈 찡그리기',
  '왼눈 크게 뜨기', '오른눈 크게 뜨기', '턱 내밀기', '턱 왼쪽 이동', '입 벌리기', '턱 오른쪽 이동',
  '입술 닫기', '왼쪽 보조개', '오른쪽 보조개', '왼쪽 입꼬리 내리기', '오른쪽 입꼬리 내리기',
  '입술 둥글게 벌리기', '입 왼쪽 이동', '왼쪽 아랫입술 내리기', '오른쪽 아랫입술 내리기',
  '왼쪽 입술 누르기', '오른쪽 입술 누르기', '입술 오므리기', '입 오른쪽 이동',
  '아랫입술 말기', '윗입술 말기', '아랫입술 밀어 올리기', '윗입술 밀어 올리기',
  '왼쪽 입꼬리 올리기', '오른쪽 입꼬리 올리기', '왼쪽 입 옆으로 당기기', '오른쪽 입 옆으로 당기기',
  '왼쪽 윗입술 올리기', '오른쪽 윗입술 올리기', '왼쪽 코 찡그리기', '오른쪽 코 찡그리기',
];

const groups = {
  '주요': [9, 10, 3, 44, 45, 25],
  '눈': [9, 10, 19, 20, 21, 22, 11, 12, 13, 14, 15, 16, 17, 18],
  '눈썹·볼': [1, 2, 3, 4, 5, 6, 7, 8],
  '입': [44, 45, 30, 31, 27, 32, 38, 28, 29, 33, 39, 34, 35, 36, 37, 40, 41, 42, 43, 46, 47, 48, 49],
  '턱·코': [25, 23, 24, 26, 50, 51],
};

const duration = 5000;
const capacity = 180; // More than five seconds at the camera sampler's maximum rate.
const peakWindow = 250;

export function createExpressions(panel) {
  const buttons = panel.querySelector('#groups');
  const list = panel.querySelector('#motions');
  const name = panel.querySelector('#selected');
  const value = panel.querySelector('#strength');
  const chart = panel.querySelector('canvas');
  const context = chart.getContext('2d');
  const history = new Float32Array(capacity * names.length);
  const times = new Float64Array(capacity);
  let count = 0;
  let latest = -1;
  let selected = 9;
  let rows = [];
  let lastUpdate = 0;
  let color;

  function draw() {
    const { width, height } = chart;
    context.clearRect(0, 0, width, height);
    if (!count) return;
    context.strokeStyle = color;
    context.lineJoin = 'round';
    context.lineWidth = Math.max(1.6, height / 36);
    context.beginPath();
    for (let i = 0; i < count; i++) {
      const slot = (latest + capacity - i) % capacity;
      const age = times[latest] - times[slot];
      if (age > duration) break;
      const score = history[slot * names.length + selected];
      context.lineTo(width * (1 - age / duration), 3 + (1 - score) * (height - 6));
    }
    context.stroke();
  }

  function showPeak(row, percent) {
    // Read the existing trace so a missing face or a group change cannot
    // leave behind a marker from a different movement.
    let peak = 0;
    for (let i = 1; i < count; i++) {
      const slot = (latest + capacity - i) % capacity;
      if (times[latest] - times[slot] >= peakWindow) break;
      peak = Math.max(peak, history[slot * names.length + row.index]);
    }
    const high = Math.round(100 * peak);
    // Only draw a tick when there is room to separate it from the live bar.
    const marker = high - percent >= 8 ? high : 0;
    if (row.marker === marker) return;
    row.marker = marker;
    row.meter.style.backgroundImage = marker
      ? `linear-gradient(to right, transparent ${marker - 4}%, var(--mint) 0 ${marker}%, transparent 0)` : '';
  }

  function render(quickOnly = false) {
    let redraw = !quickOnly;
    for (const row of rows) {
      if (quickOnly && !row.meter) continue;
      const percent = count ? Math.round(100 * history[latest * names.length + row.index]) : null;
      if (row.meter) showPeak(row, percent);
      if (row.percent !== percent) {
        row.percent = percent;
        row.bar.style.transform = 'scaleX(' + (percent || 0) / 100 + ')';
        row.reading.textContent = percent === null ? '—' : percent + '%';
      }
      if (row.index === selected && value.textContent !== row.reading.textContent) {
        value.textContent = row.reading.textContent;
        redraw = true;
      }
    }
    if (redraw) draw();
  }

  function select(index) {
    selected = index;
    name.textContent = names[index];
    for (const row of rows) row.button.setAttribute('aria-pressed', String(row.index === index));
    render();
  }

  function showGroup(label) {
    for (const button of buttons.children) button.setAttribute('aria-pressed', String(label === button.textContent));
    list.replaceChildren();
    rows = groups[label].map(index => {
      const button = document.createElement('button');
      const title = document.createElement('span');
      title.textContent = names[index];
      const meter = document.createElement('span');
      meter.className = 'meter';
      const bar = document.createElement('span');
      meter.append(bar);
      const reading = document.createElement('span');
      button.append(title, meter, reading);
      button.addEventListener('click', () => select(index));
      list.append(button);
      const quick = index === 9 || index === 10 || index === 44 || index === 45;
      if (quick) meter.title = '막대는 현재 강도, 짧은 눈금은 최근 0.25초의 최고 강도예요.';
      return { index, button, bar, reading, meter: quick ? meter : null, marker: 0 };
    });
    list.scrollTop = 0;
    select(groups[label][0]);
  }

  for (const label of Object.keys(groups)) {
    const button = document.createElement('button');
    button.textContent = label;
    button.addEventListener('click', () => showGroup(label));
    buttons.append(button);
  }
  showGroup('주요');

  new ResizeObserver(([entry]) => {
    const ratio = Math.min(devicePixelRatio, 2);
    chart.width = Math.round(entry.contentRect.width * ratio);
    chart.height = Math.round(entry.contentRect.height * ratio);
    color = getComputedStyle(chart).color;
    draw();
  }).observe(chart);

  function update({ time, scores }) {
    latest = (latest + 1) % capacity;
    count = Math.min(capacity, count + 1);
    history.set(scores, latest * names.length);
    times[latest] = time;
    if (panel.hidden) return;
    // A short blink or corner lift can peak between two full panel updates.
    const quickOnly = count > 1 && time - lastUpdate < 66;
    render(quickOnly);
    if (!quickOnly) lastUpdate = time;
  }

  function clear() {
    if (!count) return;
    history.fill(0);
    times.fill(0);
    count = 0;
    latest = -1;
    render();
  }

  return { update, clear, render };
}
