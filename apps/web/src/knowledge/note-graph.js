import { positionPageLabel } from '../reader/pdf-positions.mjs';
import { requestKnowledge } from './knowledge-client.mjs';

// Notes are stored once; only the outline presentation repeats references.
export function mountNoteGraph(root, options) {
  const url = options.api + '/knowledge',
    selected = new Set();
  let graph,
    busy = false,
    draftBlocked = false,
    destroyed = false;
  const controller = new AbortController();
  const disabledControls = new Map();
  const publishStatus = () =>
    options.onStatus?.({
      busy,
      error: error.textContent || '',
      navigationBlocked: busy || draftBlocked,
    });
  function lockControls() {
    for (const input of root.querySelectorAll('input, textarea, select, button')) {
      disabledControls.set(input, input.disabled);
      input.disabled = true;
    }
  }
  function unlockControls() {
    for (const [input, disabled] of disabledControls) input.disabled = disabled;
    disabledControls.clear();
  }
  const id = () => crypto.randomUUID(),
    ref = (n) => ({ record_id: n.id, revision_id: n.revision_id });
  const relations = {
    part_of: '组成部分',
    refines: '细化主张',
    supports: '支持',
    qualifies: '限定边界',
    challenges: '提出异议',
    responds_to: '回应',
    warrants: '论证依据',
  };
  const kinds = {
    context: '解释 / 主张',
    observation: '观察 / 证据',
    question: '疑问',
    correction: '修正',
    boundary: '边界 / 条件',
  };
  const states = {
    proposed: '待审阅',
    accepted: '已接受',
    stale: '来源已变 · 待重审',
    rejected: '已拒绝',
    archived: '已归档',
    applied: '已合并',
    reverted: '已撤销',
  };
  const el = (tag, text) => {
    const n = document.createElement(tag);
    if (text !== undefined) n.textContent = text;
    return n;
  };
  const error = el('p');
  error.setAttribute('role', 'alert');
  const content = el('div');
  root.append(error, content);
  const dialog = el('dialog');
  root.append(dialog);
  dialog.addEventListener('cancel', (event) => {
    if (busy || draftBlocked) event.preventDefault();
  });
  const warnBeforeUnload = (event) => {
    if (busy || draftBlocked) event.preventDefault();
  };
  window.addEventListener('beforeunload', warnBeforeUnload);
  const run = (fn) => async () => {
    if (busy || destroyed) return;
    busy = true;
    error.textContent = '';
    lockControls();
    publishStatus();
    try {
      await fn();
    } catch (e) {
      if (!destroyed) {
        const message =
          e.status === 409
            ? `${e.message}。编辑内容仍保留。请下载草稿或关闭编辑窗口后刷新笔记，再重新打开对照当前内容；系统不会自动覆盖。`
            : e.message;
        error.textContent = message;
        const local = dialog.querySelector('[role=alert]');
        if (local) local.textContent = message;
      }
    } finally {
      busy = false;
      unlockControls();
      if (!destroyed) publishStatus();
    }
  };
  const button = (text, fn) => {
    const b = el('button', text);
    b.type = 'button';
    b.onclick = run(fn);
    return b;
  };
  async function request(path = '', method = 'GET', body) {
    const requestOptions = {
      method,
      signal: controller.signal,
      headers: { 'Content-Type': 'application/json' },
      ...(body ? { body: JSON.stringify(body) } : {}),
    };
    let result;
    if (options.lightweight) result = await requestKnowledge(url + path, requestOptions);
    else {
      const response = await fetch(url + path, requestOptions);
      result = await response.json();
      if (!response.ok) {
        const failure = Error(
          typeof result.detail === 'string' ? result.detail : JSON.stringify(result.detail),
        );
        failure.status = response.status;
        throw failure;
      }
    }
    if (destroyed) return result;
    graph = result;
    render();
    return result;
  }
  const change = (notes = [], links = [], native_anchor_ids = {}) =>
    request('', 'PUT', {
      base_version: graph.version,
      actor: options.actor(),
      notes,
      links,
      native_anchor_ids,
      ...(Object.keys(native_anchor_ids).length
        ? { pdf_revision: options.annotationRevision() }
        : {}),
    });
  function field(form, label, input) {
    input.setAttribute('aria-label', label);
    const wrapper = el('label', label);
    wrapper.append(input);
    form.append(wrapper);
    return input;
  }
  function select(items, value) {
    const s = el('select');
    for (const [k, v] of items) s.add(new Option(v, k));
    if (value !== undefined) s.value = value;
    return s;
  }
  function form(title) {
    if (draftBlocked) throw Error('浏览器无法保留当前草稿，请先下载草稿再关闭。');
    draftBlocked = false;
    dialog.replaceChildren();
    dialog.append(el('h2', title));
    const f = el('form');
    const local = el('p');
    local.setAttribute('role', 'alert');
    f.append(local);
    dialog.append(f);
    dialog.showModal();
    return f;
  }
  function submit(f, label, fn) {
    const b = el('button', label);
    b.type = 'submit';
    f.append(
      b,
      button('取消', () => {
        if (draftBlocked) throw Error('浏览器无法保留当前草稿，请先下载草稿再关闭。');
        dialog.close();
      }),
    );
    f.onsubmit = (e) => {
      e.preventDefault();
      run(async () => {
        await fn();
        dialog.close();
      })();
    };
  }
  function edit(note) {
    const draftKey = `xuntu:note-draft:${options.api}:${note?.id || 'new'}`;
    let restored;
    try {
      restored = JSON.parse(sessionStorage.getItem(draftKey) || 'null');
    } catch {
      /* Recovery is optional. */
    }
    if (
      restored &&
      (typeof restored.body !== 'string' ||
        !kinds[restored.kind] ||
        typeof restored.recordId !== 'string')
    )
      restored = null;
    // Reconcile an earlier save whose response may have been lost before retrying.
    note = note || (restored && graph.notes[restored.recordId]);
    if (note?.sample || graph.notes[note?.id]?.sample)
      throw Error('人工样例请在「打样」标签中编辑和确认。');
    const recordId = note?.id || restored?.recordId || id();
    const capturedAnchor = restored?.anchor || options.anchor();
    const capturedSnapshot = restored?.anchor_snapshot || options.anchorSnapshot?.(capturedAnchor);
    const capturedPdfRevision = restored?.pdf_revision || options.annotationRevision();
    const anchorIdentity = (value) =>
      value &&
      JSON.stringify({
        type: value.type,
        text: value.text || '',
        position: value.position,
        source_sha256: value.source_sha256,
        ...(Object.hasOwn(value, 'xuntu_text_source')
          ? { xuntu_text_source: value.xuntu_text_source }
          : {}),
      });
    const f = form(note ? '编辑笔记' : '新建笔记'),
      text = field(f, '内容', el('textarea'));
    text.rows = 6;
    text.required = true;
    text.value = restored?.body ?? note?.body ?? options.draft?.() ?? '';
    const kind = field(
      f,
      '笔记类型',
      select(Object.entries(kinds), restored?.kind || note?.kind || 'context'),
    );
    const attach = field(f, '关联当前 PDF 高亮（会先保存标注）', el('input'));
    attach.type = 'checkbox';
    attach.checked = restored ? !!restored.attach : !note && !!capturedAnchor;
    if (capturedSnapshot)
      f.append(
        el(
          'blockquote',
          `本次关联出处 · p.${positionPageLabel(capturedSnapshot.position)}：${capturedSnapshot.text || ''}`,
        ),
      );
    if (note) f.append(el('p', '保存后，引用旧版本的关系会标为待重审。已有来源和条件保留。'));
    const recovery = el(
      'p',
      restored
        ? '已恢复此标签页的草稿，请对照当前已保存内容。'
        : '关闭编辑窗口保留此标签页的草稿；关闭浏览器标签页前可下载草稿。',
    );
    recovery.className = 'note-draft-hint';
    f.append(recovery);
    if (restored && note) f.append(el('blockquote', '服务器当前内容：' + note.body));
    const draft = () => ({
      recordId,
      body: text.value,
      kind: kind.value,
      attach: attach.checked,
      anchor: capturedAnchor || null,
      anchor_snapshot: capturedSnapshot || null,
      pdf_revision: capturedPdfRevision,
      base_version: graph.version,
      revision_id: note?.revision_id || null,
    });
    const baseContent = JSON.stringify({
      body: note?.body || '',
      kind: note?.kind || 'context',
      attach: false,
    });
    let downloadedDraft = null;
    const preserve = () => {
      const snapshot = JSON.stringify(draft());
      try {
        sessionStorage.setItem(draftKey, snapshot);
        draftBlocked = false;
        recovery.textContent = '草稿已保留在此标签页；关闭浏览器标签页前可下载草稿。';
      } catch {
        const dirty =
          JSON.stringify({ body: text.value, kind: kind.value, attach: attach.checked }) !==
          baseContent;
        draftBlocked = dirty && downloadedDraft !== snapshot;
        recovery.textContent = '浏览器无法保留草稿，请先下载草稿再关闭。';
      }
      publishStatus();
    };
    f.addEventListener('input', preserve);
    f.addEventListener('change', preserve);
    f.append(
      button('下载笔记草稿', () => {
        const snapshot = JSON.stringify(draft());
        const url = URL.createObjectURL(new Blob([snapshot], { type: 'application/json' }));
        const link = el('a');
        link.href = url;
        link.download = `note-${recordId}-draft.json`;
        link.click();
        URL.revokeObjectURL(url);
        downloadedDraft = snapshot;
        draftBlocked = false;
        recovery.textContent = '已发起当前草稿下载；继续编辑后需要重新下载或恢复浏览器草稿保存。';
      }),
    );
    submit(f, '保存笔记', async () => {
      preserve();
      if (attach.checked) {
        if (
          (capturedSnapshot &&
            anchorIdentity(capturedSnapshot) !==
              anchorIdentity(options.anchorSnapshot?.(capturedAnchor))) ||
          (!capturedSnapshot &&
            restored?.pdf_revision &&
            restored.pdf_revision !== options.annotationRevision())
        ) {
          throw Error(
            '草稿对应的 PDF 出处已变化，请取消关联以保存自由笔记，或重新核对高亮后建立笔记。',
          );
        }
        await options.beforeAnchor();
      }
      const anchor = attach.checked ? capturedAnchor : null;
      if (attach.checked && !anchor) throw Error('请先在 PDF 中选择高亮');
      const edited = {
        ...(note || { id: recordId, document_id: options.project }),
        revision_id: id(),
        kind: kind.value,
        body: text.value,
        status: 'draft',
        anchor_ids: note?.anchor_ids || [],
      };
      await change([edited], [], anchor ? { [edited.id]: [anchor] } : {});
      draftBlocked = false;
      try {
        sessionStorage.removeItem(draftKey);
      } catch {
        /* Saved content remains on the server. */
      }
    });
    preserve();
  }
  function linkForm(existing) {
    const f = form(existing ? '审阅关系' : '连接已有笔记');
    const notes = Object.values(graph.notes)
      .filter((n) => n.status !== 'archived')
      .map((n) => [n.id, n.body.slice(0, 70)]);
    const source = field(f, '子笔记 / 提供信息的笔记', select(notes, existing?.source.record_id));
    const relation = field(
      f,
      '关系',
      select(Object.entries(relations), existing?.relation || 'part_of'),
    );
    const target = field(f, '父笔记 / 被解释的对象', el('select'));
    function targets() {
      target.replaceChildren();
      const choices =
        relation.value === 'warrants'
          ? Object.values(graph.links)
              .filter(
                (l) =>
                  l.relation === 'supports' && ['proposed', 'accepted'].includes(l.review_state),
              )
              .map((l) => [
                l.id,
                graph.notes[l.source.record_id]?.body.slice(0, 25) +
                  ' → ' +
                  graph.notes[l.target.record_id]?.body.slice(0, 25),
              ])
          : notes;
      for (const [k, v] of choices) target.add(new Option(v, k));
      if (existing) target.value = existing.target.record_id;
    }
    relation.onchange = targets;
    targets();
    const role = field(
      f,
      '在这个论证中的角色',
      select(
        [
          ['', '不指定'],
          ['claim', '主张'],
          ['reason', '理由'],
          ['evidence', '证据'],
          ['warrant', '论证依据'],
          ['acknowledgment', '承认异议'],
          ['response', '回应'],
        ],
        existing?.role || '',
      ),
    );
    const rationale = field(f, '关系说明', el('textarea'));
    rationale.required = true;
    rationale.value = existing?.rationale || '';
    const accept = field(f, '我已核对当前两个版本及适用边界，接受此关系', el('input'));
    accept.type = 'checkbox';
    if (existing?.scope_refs.length)
      f.append(
        el(
          'p',
          '适用边界：' +
            existing.scope_refs
              .map((r) => graph.notes[r.record_id]?.body || r.record_id)
              .join('；'),
        ),
      );
    submit(f, '保存关系', async () => {
      const s = graph.notes[source.value],
        t = (relation.value === 'warrants' ? graph.links : graph.notes)[target.value];
      if (!s || !t) throw Error('请选择两个有效对象');
      await change(
        [],
        [
          {
            ...(existing || {}),
            id: existing?.id || id(),
            revision_id: id(),
            source: ref(s),
            target: { ...ref(t), kind: relation.value === 'warrants' ? 'link' : 'note' },
            relation: relation.value,
            role: relation.value === 'warrants' ? 'warrant' : role.value || null,
            rationale: rationale.value,
            scope_refs: (existing?.scope_refs || []).map((r) => ref(graph.notes[r.record_id])),
            review_state: accept.checked ? 'accepted' : 'proposed',
            reviewed_by: accept.checked ? options.actor() : null,
          },
        ],
      );
    });
  }
  async function history(note) {
    if (options.lightweight) await request('?history=' + encodeURIComponent(note.id));
    const f = form('笔记历史');
    for (const rev of Object.values(graph.revisions)
      .filter((r) => r.record_type === 'note' && r.record_id === note.id)
      .reverse()) {
      f.append(el('small', rev.created_at + ' · ' + rev.actor.id), el('p', rev.payload.body));
      for (const input of rev.input_revision_ids || []) {
        const original = graph.revisions[input];
        if (original)
          f.append(el('blockquote', `来源 · ${original.actor.id}: ${original.payload.body}`));
      }
    }
    f.append(button('关闭', () => dialog.close()));
  }
  function mergeForm() {
    const notes = [...selected]
      .map((k) => graph.notes[k])
      .filter((n) => n && n.status !== 'archived');
    if (notes.some((n) => n.sample)) {
      for (const note of notes) if (note.sample) selected.delete(note.id);
      throw Error('人工样例不能使用普通笔记合并，请在「打样」标签中逐条核对。');
    }
    if (notes.length < 2) throw Error('请勾选至少两条笔记');
    const f = form('预览合并');
    f.append(
      el('p', '仅合并相同主张、相同边界。原笔记及关系保留为来源；不同条件或相反主张请分别保留。'),
    );
    for (const n of notes) f.append(el('blockquote', n.body));
    const body = field(f, '合并后的内容', el('textarea'));
    body.rows = 6;
    body.required = true;
    body.value = notes.map((n) => n.body).join('\n\n');
    const scope = field(f, '说明为何适用范围、否定关系和不确定程度一致', el('textarea'));
    scope.required = true;
    submit(f, '保存合并预览', async () => {
      const preview = {
        id: id(),
        revision_id: id(),
        document_id: options.project,
        kind: notes[0].kind,
        body: body.value,
        status: 'draft',
        qualifiers: notes[0].qualifiers,
        anchor_ids: [...new Set(notes.flatMap((n) => n.anchor_ids))],
      };
      const preview_links = notes.map((n) => ({
        id: id(),
        revision_id: id(),
        source: ref(n),
        target: { ...ref(preview), kind: 'note' },
        relation: 'part_of',
        rationale: '保留合并前的原始笔记及出处',
      }));
      const inputIds = new Set(notes.map((n) => n.id));
      const affected = Object.values(graph.links).filter(
        (l) =>
          ['proposed', 'accepted'].includes(l.review_state) &&
          [l.source, l.target, ...l.scope_refs].some((r) => inputIds.has(r.record_id)),
      );
      const boundaries = new Map();
      for (const l of affected) {
        if (l.relation === 'qualifies' && inputIds.has(l.target.record_id))
          boundaries.set(l.source.record_id, l.source);
        for (const r of l.scope_refs) boundaries.set(r.record_id, r);
      }
      for (const r of boundaries.values())
        preview_links.push({
          id: id(),
          revision_id: id(),
          source: r,
          target: { ...ref(preview), kind: 'note' },
          relation: 'qualifies',
          rationale: '保留原主张明确关联的共同边界',
        });
      await request('/merges', 'POST', {
        base_version: graph.version,
        proposal: {
          id: id(),
          inputs: notes.map(ref),
          classification: 'duplicate',
          rationale: scope.value,
          preview,
          preview_links,
          boundary_comparison: [
            { name: '适用范围、否定关系和不确定程度', result: 'equal', rationale: scope.value },
          ],
          link_actions: affected.map((l) => ({ link: ref(l), action: 'retain' })),
          actor: options.actor(),
          created_at: new Date().toISOString(),
        },
      });
    });
  }
  function render() {
    initialRetry.hidden = true;
    content.replaceChildren();
    const tools = el('div');
    tools.className = 'actions';
    tools.append(
      button('新建笔记', () => edit()),
      button('连接笔记', () => linkForm()),
      button('合并所选', mergeForm),
      button('刷新', () => request()),
    );
    content.append(tools);
    const seen = new Set();
    function branch(key, depth = 0) {
      const n = graph.notes[key],
        box = el('details');
      box.className = 'graph-note';
      box.dataset.noteId = key;
      const summary = el('summary', n.body.slice(0, 65));
      box.append(summary);
      if (n.sample)
        box.append(
          el('small', n.sample.kind === 'term' ? '人工名词样例' : '人工事实样例'),
          el('p', '请在「打样」标签中编辑和确认此样例。'),
        );
      if (seen.has(key) || depth >= 30) {
        summary.textContent = '↗ 共享引用 · ' + n.body.slice(0, 50);
        box.append(n.sample ? button('历史', () => history(n)) : button('查看笔记', () => edit(n)));
        return box;
      }
      seen.add(key);
      box.append(el('p', n.body));
      if (!n.sample) {
        const choose = el('label', '选入合并');
        choose.className = 'inline-label';
        const check = el('input');
        check.type = 'checkbox';
        check.checked = selected.has(key);
        check.onchange = () => (check.checked ? selected.add(key) : selected.delete(key));
        choose.prepend(check);
        box.append(choose);
      }
      const actions = el('div');
      actions.className = 'actions';
      if (!n.sample) actions.append(button('编辑', () => edit(n)));
      actions.append(button('历史', () => history(n)));
      box.append(actions);
      for (const anchorId of n.anchor_ids) {
        const anchor = graph.anchors[anchorId];
        box.append(el('blockquote', anchor?.text || '历史摘录未保存'));
        box.append(
          button('查看 PDF 出处', () => {
            error.textContent =
              options.navigate(
                anchorId,
                anchor && { ...anchor, source_sha256: anchor.source_sha256 || graph.source_sha256 },
              ) || '';
          }),
        );
      }
      for (const cite of n.citations)
        box.append(
          el('blockquote', cite.quote),
          button('跳至证据页', () => {
            error.textContent =
              options.navigate(null, {
                source_sha256: graph.source_sha256,
                position: {
                  pageIndex: graph.sources.find((s) => s.id === cite.block_id)?.page - 1,
                },
              }) || '';
          }),
        );
      for (const q of n.qualifiers) box.append(el('p', `${q.name}: ${q.value ?? q.reason}`));
      for (const edge of Object.values(graph.links).filter(
        (l) => l.target.record_id === key || l.source.record_id === key,
      )) {
        if (edge.review_state === 'archived') continue;
        box.append(
          button(
            `${relations[edge.relation]} · ${states[edge.review_state]} · ${graph.notes[edge.source.record_id]?.body.slice(0, 22) || ''} → ${graph.notes[edge.target.record_id]?.body.slice(0, 22) || '关系'}`,
            () => linkForm(edge),
          ),
        );
      }
      for (const child of graph.outline.children[key] || [])
        box.append(branch(child.note_id, depth + 1));
      return box;
    }
    if (!Object.keys(graph.notes).length)
      content.append(el('p', '从一条主张、证据或边界笔记开始。笔记可连接到多个主张。'));
    for (const key of graph.outline.roots) content.append(branch(key));
    for (const receipt of Object.values(graph.merges)) {
      const p = receipt.proposal,
        box = el('details');
      box.append(
        el('summary', '合并 · ' + states[p.state]),
        el('p', p.preview?.body || p.rationale),
        el('p', '范围核对：' + p.rationale),
      );
      for (const input of p.inputs) {
        const r = graph.revisions[input.revision_id];
        if (r) box.append(el('blockquote', r.actor.id + ' · ' + r.payload.body));
      }
      box.append(el('small', `保留 ${p.link_actions.length} 条原关系；原笔记和证据保留。`));
      const decide = (action) =>
        request('/merges/' + encodeURIComponent(p.id), 'POST', {
          base_version: graph.version,
          actor: options.actor(),
          action,
        });
      if (p.state === 'proposed') box.append(button('接受合并', () => decide('accept')));
      if (['proposed', 'stale'].includes(p.state))
        box.append(button('拒绝合并', () => decide('reject')));
      if (p.state === 'applied') box.append(button('撤销合并', () => decide('undo')));
      content.append(box);
    }
  }
  const initialRetry = button('重新载入笔记', () => request());
  content.textContent = '正在载入笔记…';
  root.insertBefore(initialRetry, content);
  run(() => request())();
  return {
    reload: () => run(() => request())(),
    destroy: () => {
      destroyed = true;
      window.removeEventListener('beforeunload', warnBeforeUnload);
      controller.abort();
      root.replaceChildren();
    },
  };
}
