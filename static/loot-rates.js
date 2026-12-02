(() => {
  const el = id => document.getElementById(id);
  const table = el('list');
  const tip = el('loot-tip');
  const detailCache = new Map();
  let data = null;
  let itemsByName = new Map();
  let revision = 0;
  let lastRows = '';
  let anchor = null;
  let detailRequest;
  let loadTimer;
  let closeTimer;
  let expiryTimer;

  function element(tag, text, css) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (css) node.className = css;
    return node;
  }

  async function api(path, options = {}) {
    const response = await fetch(path, {cache: 'no-store', credentials: 'same-origin', ...options});
    const value = await response.json();
    if (!response.ok) {
      const error = new Error(value.error || '读取失败，请重试');
      error.status = response.status;
      throw error;
    }
    return value;
  }

  function icon(slot) {
    const image = element('span', null, 'item-icon');
    const columns = data.iconAtlas.columns;
    slot = Number.isInteger(slot) && slot >= 0 ? slot : 0;
    image.style.setProperty('--columns', columns);
    image.style.setProperty('--col', slot % columns);
    image.style.setProperty('--row', Math.floor(slot / columns));
    image.setAttribute('aria-hidden', 'true');
    return image;
  }

  const percent = p => (100 * p).toFixed(2) + '%';

  // Two-sided Wilson score interval for the proportion of encounters with a drop.
  function interval(hits, total) {
    const z = 1.959963984540054;
    const p = hits / total;
    const denominator = 1 + z * z / total;
    const center = p + z * z / (2 * total);
    const margin = z * Math.sqrt((p * (1 - p) + z * z / (4 * total)) / total);
    return [hits === 0 ? 0 : (center - margin) / denominator,
            hits === total ? 1 : (center + margin) / denominator];
  }

  function hideTip() {
    clearTimeout(closeTimer);
    clearTimeout(loadTimer);
    if (detailRequest) detailRequest.abort();
    detailRequest = null;
    if (anchor) anchor.removeAttribute('aria-describedby');
    anchor = null;
    tip.hidden = true;
    tip.replaceChildren();
  }

  function positionTip() {
    if (!anchor || tip.hidden) return;
    const r = anchor.getBoundingClientRect();
    const gap = 7, edge = 8;
    const width = document.documentElement.clientWidth;
    const height = document.documentElement.clientHeight;
    if (r.bottom <= 0 || r.top >= height || r.right <= 0 || r.left >= width) {
      hideTip();
      return;
    }
    const w = tip.offsetWidth, h = tip.offsetHeight;
    let x = r.left, y = r.bottom + gap;
    if (r.right + gap + w <= width - edge) {
      x = r.right + gap;
      y = r.top;
    } else if (r.left - gap - w >= edge) {
      x = r.left - gap - w;
      y = r.top;
    } else if (y + h > height - edge && r.top > height - r.bottom) {
      y = r.top - h - gap;
    }
    tip.style.left = Math.max(edge, Math.min(x, width - w - edge)) + 'px';
    tip.style.top = Math.max(edge, Math.min(y, height - h - edge)) + 'px';
  }

  function drawDetails(item, detail) {
    tip.replaceChildren();
    const heading = element('div', null, 'tip-heading');
    const title = element('div');
    title.append(element('strong', item.name, 'tip-name'),
                 element('div', [item.category, item.group].filter(Boolean).join(' · '), 'tip-meta'));
    heading.append(icon(item.icon), title);
    tip.append(heading);
    if (!detail) {
      tip.append(element('p', '读取属性中…', 'tip-meta'));
    } else if (!detail.variants.length) {
      tip.append(element('p', '图鉴暂无独立的属性说明。', 'tip-meta'));
    } else {
      for (const variant of detail.variants) {
        const part = element('section', null, 'tip-variant');
        const labels = [];
        if (Number(variant.level) > 0) labels.push(variant.level + ' 品');
        if (detail.variants.length > 1) labels.push('模板 ' + variant.template);
        if (labels.length) part.append(element('p', labels.join(' · '), 'tip-grade'));
        if (variant.attributes.length) {
          const list = element('ul', null, 'attributes');
          variant.attributes.forEach(stat => list.append(element('li', stat)));
          part.append(list);
        }
        variant.effects.forEach(effect => part.append(element('p', effect, 'effect')));
        variant.description.forEach(line => part.append(element('p', line, 'flavor')));
        if (part.childElementCount) tip.append(part);
      }
    }
    positionTip();
  }

  function showTip(button) {
    clearTimeout(closeTimer);
    if (anchor === button || !data) return;
    hideTip();
    const item = itemsByName.get(button.closest('tr').dataset.name);
    if (!item) return;
    anchor = button;
    button.setAttribute('aria-describedby', tip.id);
    tip.hidden = false;
    tip.scrollTop = 0;
    if (button.classList.contains('rate-trigger')) {
      tip.className = 'rate-tip';
      tip.append(element('strong', '95% 置信区间', 'tip-name'));
      if (data.total) {
        const [low, high] = interval(item.hits, data.total);
        tip.append(element('p', percent(low) + ' – ' + percent(high), 'interval'),
                   element('p', data.total + ' 场中有 ' + item.hits + ' 场出现 · Wilson 双侧区间', 'tip-meta'));
      } else {
        tip.append(element('p', '暂无有效场次，无法估算区间。', 'tip-meta'));
      }
      positionTip();
      return;
    }
    tip.className = 'item-tip';
    const map = el('difficulty').value;
    const key = JSON.stringify([map, item.name]);
    const cached = detailCache.get(key);
    drawDetails(item, cached);
    if (cached) return;
    // A brief delay avoids fetching every item crossed on the way to another row.
    loadTimer = setTimeout(async () => {
      const request = new AbortController();
      detailRequest = request;
      try {
        const detail = await api('item?' + new URLSearchParams({name: item.name, map}), {signal: request.signal});
        if (request.signal.aborted || anchor !== button) return;
        detailCache.set(key, detail);
        drawDetails(item, detail);
      } catch (error) {
        if (request.signal.aborted || anchor !== button) return;
        if (error.status === 401 || error.status === 403) {
          clearData(error.message);
          return;
        }
        tip.replaceChildren(element('strong', item.name, 'tip-name'), element('p', error.message));
        positionTip();
      }
    }, 100);
  }

  function itemRow(item) {
    const row = element('tr', null, 'item-row');
    row.dataset.name = item.name;
    row.dataset.group = item.group;
    const name = element('th');
    name.scope = 'row';
    const button = element('button', null, 'item-trigger');
    button.type = 'button';
    const label = element('span');
    label.append(element('span', item.name, 'item-name'));
    if (item.summary) label.append(element('small', item.summary, 'item-summary'));
    button.append(icon(item.icon), label);
    name.append(button);
    const rate = element('td');
    const text = data.total ? percent(item.hits / data.total) : '—';
    const value = element('button', text, 'rate-trigger');
    value.type = 'button';
    value.setAttribute('aria-label', item.name + '观测掉率 ' + text + '，查看置信区间');
    rate.append(value);
    row.append(name, rate, element('td', item.hits + ' / ' + data.total), element('td', item.quantity));
    return row;
  }

  function render(preserveFocus = false) {
    const focused = document.activeElement;
    const focusedRow = preserveFocus && focused.closest('#list .item-row');
    const focusedName = focusedRow ? focusedRow.dataset.name : null;
    let replacementFocus;
    hideTip();
    const selected = el('kind').value, search = el('search').value.trim();
    const categories = new Map();
    for (const item of data?.items || []) {
      if ((selected && item.category !== selected) || !item.name.includes(search)) continue;
      if (!categories.has(item.category)) categories.set(item.category, new Map());
      const groups = categories.get(item.category);
      if (!groups.has(item.group)) groups.set(item.group, []);
      groups.get(item.group).push(item);
    }
    const fragment = document.createDocumentFragment();
    for (const [category, groups] of categories) {
      const body = element('tbody', null, 'loot-group');
      body.dataset.kind = category;
      const heading = body.insertRow();
      heading.className = 'group-heading';
      const cell = element('th');
      cell.scope = 'rowgroup';
      cell.colSpan = 4;
      const count = [...groups.values()].reduce((sum, rows) => sum + rows.length, 0);
      cell.append(element('span', category), element('span', count + ' 种', 'group-count'));
      heading.append(cell);
      for (const [group, rows] of groups) {
        if (group && group !== category) {
          const sub = body.insertRow();
          sub.className = 'subheading';
          const label = sub.insertCell();
          label.colSpan = 4;
          label.textContent = group;
        }
        for (const item of rows) {
          const row = itemRow(item);
          if (item.name === focusedName) {
            replacementFocus = row.querySelector(focused.matches('.rate-trigger') ? '.rate-trigger' : '.item-trigger');
          }
          body.append(row);
        }
      }
      fragment.append(body);
    }
    Array.from(table.tBodies).forEach(body => body.remove());
    table.append(fragment);
    if (replacementFocus) replacementFocus.focus({preventScroll: true});
    el('sample').textContent = data ? data.total : '—';
    el('empty').hidden = !data || categories.size > 0;
    el('empty').textContent = '没有符合筛选条件的物品。';
  }

  function clearData(message) {
    clearTimeout(expiryTimer);
    detailCache.clear();
    data = null;
    lastRows = '';
    itemsByName.clear();
    render();
    el('status').textContent = message;
  }

  async function refresh() {
    const version = ++revision;
    try {
      const params = new URLSearchParams({map: el('difficulty').value, boss: el('boss').value});
      const answer = await api('stats?' + params);
      if (version !== revision) return;
      const rows = JSON.stringify([answer.total, answer.items]);
      data = answer;
      el('status').textContent = '查看权限至 ' + new Date(answer.expires * 1000).toLocaleString('zh-CN');
      clearTimeout(expiryTimer);
      expiryTimer = setTimeout(refresh, Math.max(1000, answer.expires * 1000 - Date.now() + 1000));
      if (rows !== lastRows) {
        lastRows = rows;
        itemsByName = new Map(data.items.map(item => [item.name, item]));
        render(true);
      }
    } catch (error) {
      if (version === revision) clearData(error.message);
    }
  }

  function leaveTip() {
    clearTimeout(closeTimer);
    closeTimer = setTimeout(hideTip, 160);
  }
  table.addEventListener('pointerover', event => {
    const button = event.target.closest('button');
    if (button && event.pointerType !== 'touch' && !button.contains(event.relatedTarget)) showTip(button);
  });
  table.addEventListener('pointerout', event => {
    const button = event.target.closest('button');
    if (button && event.pointerType !== 'touch' && !button.contains(event.relatedTarget)) leaveTip();
  });
  table.addEventListener('focusin', event => {
    if (event.target.matches('button')) showTip(event.target);
  });
  table.addEventListener('focusout', leaveTip);
  table.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (button) showTip(button);
  });
  tip.addEventListener('pointerenter', () => clearTimeout(closeTimer));
  tip.addEventListener('pointerleave', leaveTip);
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && anchor) {
      event.preventDefault();
      hideTip();
    }
  });
  document.addEventListener('pointerdown', event => {
    if (anchor && !anchor.contains(event.target) && !tip.contains(event.target)) hideTip();
  });
  window.addEventListener('resize', positionTip);
  document.addEventListener('scroll', event => {
    if (!tip.contains(event.target)) positionTip();
  }, true);
  for (const id of ['difficulty', 'boss']) el(id).addEventListener('change', () => {
    clearData('正在读取首领掉落…');
    refresh();
  });
  el('search').addEventListener('input', () => render());
  el('kind').addEventListener('change', () => render());

  async function openFromLocation() {
    const ticket = location.hash.slice(1);
    if (ticket) {
      history.replaceState(null, '', location.pathname);
      ++revision;
      clearData('正在核对查看权限…');
      try {
        await api('session', {method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ticket})});
      } catch (error) {
        clearData(error.message);
        return;
      }
    }
    await refresh();
  }
  window.addEventListener('hashchange', openFromLocation);
  setInterval(() => { if (!document.hidden) refresh(); }, 15000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
  openFromLocation();
})();
