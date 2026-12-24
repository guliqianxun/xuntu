import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { XunzhiMark } from '../app/BrandMarks';
import { ApiError, api } from '../app/api';
import { serverText } from '../app/i18n';
import { AI_SETTINGS_EVENT, OPEN_SETTINGS_EVENT } from '../app/ServerSettings';
import { loadFootprints } from '../app/useXunzhiGrowth';
import { XunzhiHead } from '../app/XunzhiFigure';
import { cartLine } from '../app/xunzhi-growth';
import { fillPrompt, frameFilled, type FillFrame } from '../app/xunzhi-fill';
import { emitRssChanged } from '../library/rss-types';
import type { WebImportJob } from '../library/WebImportDialog';
import { RichMarkdownView, type RichCitationRef } from '../ui';
import { MathView } from '../ui/MathView';
import { LATEX_MACROS_CHANGED, useLatexMacros } from '../ui/latex-macros';
import { dropConversation, keepConversation, useKeptConversations } from './kept-conversations';
import { candidateRows, fillConfirm, keepList } from './topic-fill';
import './pi-agent.css';

type AgentPackInfo = {
  pack_id: string;
  title: string;
  description: string;
  tool_names: string[];
  action_types: string[];
};

type AgentCapabilities = {
  configured: boolean;
  model_label: string | null;
  profile_id?: string | null;
  profile_name?: string | null;
  error: string | null;
  packs: AgentPackInfo[];
};

type AgentSessionSummary = {
  id: string;
  title: string;
  created_at: number;
  updated_at: number;
  message_count: number;
  pending_proposals: number;
};

type ToolTraceItem = {
  tool_name: string;
  label: string;
  status: 'ok' | 'error';
  summary: string;
  detail?: Record<string, unknown>;
};

type CitedPaperCard = {
  id: string;
  title: string;
  source_kind: string;
  state: string;
  filename?: string | null;
  source_url?: string | null;
  parent_paper_id?: string | null;
  collection_names: string[];
  snippet?: string | null;
  page?: number | null;
  block_id?: string | null;
};

type ExternalPaperCard = {
  source: 'arxiv' | 'openalex';
  external_id: string;
  title: string;
  authors: string[];
  published?: string | null;
  venue?: string | null;
  abstract: string;
  landing_url?: string | null;
  html_url?: string | null;
  pdf_url?: string | null;
  doi?: string | null;
  cited_by_count?: number | null;
  already_in_library: boolean;
  library_paper_id?: string | null;
};

type ActionProposal = {
  proposal_id: string;
  session_id: string;
  action_type:
    | 'create_collection'
    | 'organize_papers'
    | 'attach_papers'
    | 'import_web_urls'
    | 'subscribe_rss_feed'
    | 'save_rss_entries'
    | 'follow_up_rss_entries'
    | 'build_object_canvas'
    | string;
  title: string;
  summary: string;
  payload: Record<string, unknown>;
  status: 'pending' | 'executed' | 'dismissed' | 'failed';
  created_at: number;
  resolved_at?: number | null;
  result?: Record<string, unknown> | null;
  error?: string | null;
};

type AgentMessage = {
  id: string;
  session_id: string;
  role: 'user' | 'assistant';
  content: string;
  trace: ToolTraceItem[];
  cited_papers: CitedPaperCard[];
  external_papers: ExternalPaperCard[];
  proposals: ActionProposal[];
  model_label: string;
  created_at: number;
};

type ProposalConfirmResponse = {
  proposal: ActionProposal;
  organization_changed: boolean;
  papers_changed: boolean;
  web_jobs: WebImportJob[];
};

const STARTER_PROMPTS = [
  '以 PI 导师视角审视当前论文的实验设置与消融是否严谨，并提炼「笔记×图表素材」白板提案',
  '盘点我的本地文献库与现有分类，建议如何按研究主题新建分类并归类',
  '盘点订阅信箱热榜未读动态或检索近期 arXiv 预印本，筛选值得入库精读的论文',
];

function ProposalPayloadPreview({ proposal }: { proposal: ActionProposal }) {
  const payload = proposal.payload || {};
  if (proposal.action_type === 'create_collection') {
    const name = String(payload.name ?? '');
    const parentName = payload.parent_collection_name
      ? String(payload.parent_collection_name)
      : null;
    const papers = Array.isArray(payload.paper_previews)
      ? (payload.paper_previews as Array<{ id: string; title: string }>)
      : [];
    return (
      <div className="pi-agent-proposal-details">
        <div className="pi-agent-proposal-kv">
          <span>目标分类</span>
          <strong>{parentName ? `${parentName} / ${name}` : name}</strong>
        </div>
        {papers.length > 0 && (
          <ul className="pi-agent-proposal-list">
            {papers.map((item) => (
              <li key={item.id}>{item.title}</li>
            ))}
          </ul>
        )}
      </div>
    );
  }

  if (proposal.action_type === 'organize_papers') {
    const modeLabel = payload.mode === 'replace' ? '重置分类为' : '追加加入';
    const assignments = Array.isArray(payload.assignments)
      ? (payload.assignments as Array<{
          paper_id: string;
          paper_title: string;
          collection_names: string[];
        }>)
      : [];
    return (
      <div className="pi-agent-proposal-details">
        <div className="pi-agent-proposal-kv">
          <span>整理方式</span>
          <strong>{modeLabel}</strong>
        </div>
        <ul className="pi-agent-proposal-list">
          {assignments.map((item) => (
            <li key={item.paper_id}>
              <span>{item.paper_title}</span>
              <em>{(item.collection_names || []).join('、') || '移出所有我的分类'}</em>
            </li>
          ))}
        </ul>
      </div>
    );
  }

  if (proposal.action_type === 'attach_papers') {
    const parentTitle = String(payload.target_parent_title ?? payload.target_parent_id ?? '');
    const children = Array.isArray(payload.child_papers)
      ? (payload.child_papers as Array<{ id: string; title: string }>)
      : [];
    return (
      <div className="pi-agent-proposal-details">
        <div className="pi-agent-proposal-kv">
          <span>主体文献</span>
          <strong>{parentTitle}</strong>
        </div>
        <ul className="pi-agent-proposal-list">
          {children.map((item) => (
            <li key={item.id}>挂载：{item.title}</li>
          ))}
        </ul>
      </div>
    );
  }

  if (proposal.action_type === 'import_web_urls') {
    const items = Array.isArray(payload.items)
      ? (payload.items as Array<{
          url: string;
          title?: string;
          duplicate_papers?: Array<{ id: string; title: string }>;
        }>)
      : [];
    return (
      <ul className="pi-agent-proposal-list">
        {items.map((item) => (
          <li key={item.url}>
            <div>
              <strong>{item.title || item.url}</strong>
              <div className="pi-agent-proposal-url">{item.url}</div>
            </div>
            {item.duplicate_papers && item.duplicate_papers.length > 0 && (
              <em className="pi-agent-dup-warn">
                库内已有相似链接：{item.duplicate_papers[0].title}
              </em>
            )}
          </li>
        ))}
      </ul>
    );
  }

  if (proposal.action_type === 'subscribe_rss_feed') {
    return (
      <div className="pi-agent-proposal-details">
        <div className="pi-agent-proposal-kv">
          <span>订阅源</span>
          <strong>{String(payload.title || payload.feed_url || '')}</strong>
        </div>
        <div className="pi-agent-proposal-url">{String(payload.feed_url || '')}</div>
      </div>
    );
  }

  if (proposal.action_type === 'save_rss_entries') {
    const items = Array.isArray(payload.items)
      ? (payload.items as Array<{ id: string; title?: string; arxiv_id?: string | null }>)
      : [];
    return (
      <ul className="pi-agent-proposal-list">
        {items.map((item) => (
          <li key={item.id}>{item.title || item.id}</li>
        ))}
      </ul>
    );
  }

  if (proposal.action_type === 'follow_up_rss_entries') {
    const items = Array.isArray(payload.items)
      ? (payload.items as Array<{ id: string; title?: string }>)
      : [];
    const delayHours = Number(payload.delay_hours || 24);
    const note = String(payload.follow_up_note || '');
    return (
      <div className="pi-agent-proposal-details">
        <div className="pi-agent-proposal-kv">
          <span>跟进定时</span>
          <strong>
            {delayHours} 小时后{note ? ` · ${note}` : ''}
          </strong>
        </div>
        <ul className="pi-agent-proposal-list">
          {items.map((item) => (
            <li key={item.id}>{item.title || item.id}</li>
          ))}
        </ul>
      </div>
    );
  }

  if (proposal.action_type === 'save_latex_macros') {
    return <LatexMacrosPreview payload={payload} />;
  }

  if (proposal.action_type === 'build_object_canvas') {
    const paperTitle = typeof payload.paper_title === 'string' ? payload.paper_title : '';
    const nodeCount = Array.isArray(payload.nodes)
      ? payload.nodes.length
      : typeof payload.node_count === 'number'
        ? payload.node_count
        : null;
    if (!paperTitle && nodeCount === null) return null;
    return (
      <div className="pi-agent-proposal-details">
        {paperTitle && (
          <div className="pi-agent-proposal-kv">
            <span>目标文献</span>
            <strong>{paperTitle}</strong>
          </div>
        )}
        {nodeCount !== null && (
          <div className="pi-agent-proposal-kv">
            <span>画布节点</span>
            <strong>{nodeCount} 项</strong>
          </div>
        )}
      </div>
    );
  }

  return null;
}

type ProposedMacro = {
  name: string;
  definition: string;
  source: 'arxiv_source' | 'guess';
  evidence: string;
  example?: string | null;
};

function LatexMacrosPreview({ payload }: { payload: Record<string, unknown> }) {
  const current = useLatexMacros();
  const items = Array.isArray(payload.macros) ? (payload.macros as ProposedMacro[]) : [];
  // Stable between renders, so streaming chat updates don't re-run KaTeX on every example.
  const proposed = useMemo(() => {
    const list = Array.isArray(payload.macros) ? (payload.macros as ProposedMacro[]) : [];
    return { ...current, ...Object.fromEntries(list.map((m) => [m.name, m.definition])) };
  }, [current, payload.macros]);
  const notes = Array.isArray(payload.notes) ? (payload.notes as string[]) : [];
  return (
    <div className="pi-agent-proposal-details">
      <div className="pi-agent-proposal-kv">
        <span>写入</span>
        <strong>
          {payload.scope === 'global'
            ? '我的全局公式宏库'
            : `《${String(payload.paper_title || '')}》的公式宏`}
        </strong>
      </div>
      <ul className="pi-agent-macro-list">
        {items.map((m) => (
          <li key={m.name}>
            <code>
              {m.name} → {m.definition}
            </code>
            <span className={`pi-agent-macro-source${m.source === 'guess' ? ' is-guess' : ''}`}>
              {m.source === 'guess' ? '推测' : '作者源码'} · {m.evidence}
            </span>
            {m.example && (
              <div className="pi-agent-macro-compare">
                <span>修复前</span>
                <MathView tex={m.example} />
                <span>修复后</span>
                <MathView tex={m.example} macros={proposed} />
              </div>
            )}
          </li>
        ))}
      </ul>
      {notes.map((note) => (
        <div key={note} className="pi-agent-proposal-url">
          {note}
        </div>
      ))}
    </div>
  );
}

/** A fill proposal (#57): every excerpt with its paper, page and year, each one to keep or not;
 *  confirmed only from the canvas's own page, where nothing of the source is open and stale. */
function FillProposal({
  proposal,
  busy,
  canvasOnScreen,
  kept,
  onTick,
  onConfirm,
  onDismiss,
  onOpenSource,
}: {
  proposal: ActionProposal;
  busy: boolean;
  canvasOnScreen: string | null;
  kept: Set<string> | undefined;
  onTick: (next: Set<string>) => void;
  onConfirm: (keep: string[] | undefined) => void;
  onDismiss: () => void;
  /** An excerpt's source pressed: its paper opens in this window, at its page if it has one. */
  onOpenSource: (paperId: string, page: number | null) => void;
}) {
  const rows = candidateRows(proposal.payload);
  const ticked = kept ?? new Set(rows.map((row) => row.id));
  const pending = proposal.status === 'pending';
  const button = fillConfirm(proposal.payload, canvasOnScreen, ticked);
  const dropped = Number(proposal.payload.dropped ?? 0);
  const titled = String(proposal.payload.frame_title ?? '');
  // A frame without a title is named the way the canvas names it, in the interface's language.
  const frameTitle = titled === '未命名的框' ? '未命名的框' : titled;
  const result = proposal.result ?? {};
  return (
    <div className="pi-agent-fill">
      <ul className="pi-agent-fill-list">
        {rows.map((row) => (
          <li key={row.id} className={ticked.has(row.id) ? '' : 'is-off'}>
            <label>
              {pending && (
                <input
                  type="checkbox"
                  checked={ticked.has(row.id)}
                  disabled={busy}
                  onChange={(event) => {
                    const next = new Set(ticked);
                    if (event.target.checked) next.add(row.id);
                    else next.delete(row.id);
                    onTick(next);
                  }}
                />
              )}
              <span className="pi-agent-fill-body">
                <q>{row.quote}</q>
                <span className="pi-agent-fill-meta">
                  <button
                    type="button"
                    className="pi-agent-ext-link"
                    onClick={() => onOpenSource(row.paper_id, row.page)}
                  >
                    {row.where}
                  </button>
                  <span className={row.year_from === null ? 'is-none' : ''}>{row.when}</span>
                </span>
                {row.note && <span className="pi-agent-fill-note">{row.note}</span>}
              </span>
            </label>
          </li>
        ))}
      </ul>
      {dropped > 0 && (
        <p className="pi-agent-fill-dropped">
          还有 {dropped} 条没对上原文，没有列出来，原因见上面的「检索与工具过程」
        </p>
      )}
      {proposal.status === 'executed' && (
        <p className="pi-agent-fill-done">
          已放进框「{frameTitle}」{Number(result.cards ?? 0)} 张卡；原文上新存{' '}
          {Number(result.new_highlights ?? 0)} 条高亮，用了 {Number(result.reused_highlights ?? 0)}{' '}
          条原有的
        </p>
      )}
      {pending && (
        <>
          <p className="pi-agent-fill-what">
            确认以后，每条摘录先在原文上存成一条高亮，再放进框里。
          </p>
          <div className="pi-agent-proposal-actions">
            <button
              type="button"
              className="pi-agent-small-btn is-primary"
              disabled={busy || button.disabled}
              onClick={() => onConfirm(keepList(proposal.payload, ticked))}
            >
              {busy ? '正在放…' : button.label}
            </button>
            <button
              type="button"
              className="pi-agent-small-btn"
              disabled={busy}
              onClick={onDismiss}
            >
              忽略
            </button>
          </div>
          {button.reason && <p className="pi-agent-fill-why">{button.reason}</p>}
        </>
      )}
    </div>
  );
}

function proposalStatusText(status: ActionProposal['status']): string {
  switch (status) {
    case 'pending':
      return '待确认';
    case 'executed':
      return '已执行';
    case 'dismissed':
      return '已取消';
    case 'failed':
      return '执行失败';
  }
}

const agentCache: {
  capabilities: AgentCapabilities | null;
  sessions: AgentSessionSummary[];
  messagesBySession: Map<string, AgentMessage[]>;
  activeSessionId: string | null;
  draftInput: string;
  bootstrapped: boolean;
} = {
  capabilities: null,
  sessions: [],
  messagesBySession: new Map(),
  activeSessionId: null,
  draftInput: '',
  bootstrapped: false,
};

let warmPromise: Promise<void> | null = null;

export function warmAgentRuntime(): void {
  if (agentCache.bootstrapped || warmPromise) return;
  warmPromise = Promise.all([
    api<AgentCapabilities>('/agent/capabilities'),
    api<AgentSessionSummary[]>('/agent/sessions'),
  ])
    .then(([caps, list]) => {
      agentCache.capabilities = caps;
      agentCache.sessions = list;
      agentCache.bootstrapped = true;
    })
    .catch(() => undefined)
    .finally(() => {
      warmPromise = null;
    });
}

/** 留: puts this answer, with its question, on the open document; pressed again, takes it off. */
function KeepButton({
  paperId,
  paperTitle,
  messageId,
  keptId,
  onError,
}: {
  paperId: string;
  paperTitle?: string | null;
  messageId: string;
  keptId?: string;
  onError: (message: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  const where = `《${paperTitle || '当前文档'}》的「所有标注」`;
  return (
    <button
      type="button"
      className="pi-agent-small-btn pi-agent-keep"
      aria-pressed={!!keptId}
      disabled={busy}
      title={keptId ? `已留在${where}，再点一次取消` : `把这一问一答留在${where}`}
      onClick={() => {
        setBusy(true);
        onError('');
        (keptId ? dropConversation(paperId, keptId) : keepConversation(paperId, messageId))
          .catch((failure: Error) => onError(failure.message))
          .finally(() => setBusy(false));
      }}
    >
      {keptId ? '已留' : '留'}
    </button>
  );
}

/** 寻之's cart in one line at the top of the assistant, with the way to 足迹. */
function XunzhiCartRow({ onOpenFootprints }: { onOpenFootprints: () => void }) {
  const [line, setLine] = useState<string | null>(null);
  useEffect(() => {
    let active = true;
    loadFootprints()
      .then((value) => active && setLine(cartLine(value)))
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, []);
  return (
    <div className="pi-agent-cart">
      <XunzhiHead size={16} />
      <span className="pi-agent-cart-line">{line ?? '寻之拉着车，车上是你读过的文献'}</span>
      <button type="button" className="pi-agent-cart-link" onClick={onOpenFootprints}>
        看足迹
      </button>
    </div>
  );
}

export function PiAgentDrawer({
  currentPaperId,
  currentPaperTitle,
  onOpenPaper,
  onJumpToCitation,
  onOrganizationChanged,
  onPapersChanged,
  onWebJobQueued,
  onClose,
  xunzhiShown = false,
  onOpenFootprints,
  fillFrame = null,
  onDropFillFrame,
  canvasOnScreen = null,
}: {
  currentPaperId: string | null;
  currentPaperTitle?: string | null;
  onOpenPaper: (id: string) => void;
  onJumpToCitation?: (targetPaperId: string, cite: RichCitationRef) => void;
  onOrganizationChanged: () => void;
  onPapersChanged: () => void;
  onWebJobQueued?: (job: WebImportJob) => void;
  onClose: () => void;
  /** 寻之 shown as the horse with its cart (the app preference), as in the toolbar. */
  xunzhiShown?: boolean;
  onOpenFootprints?: () => void;
  /** The canvas frame this conversation fills (#57), until the reader drops it. */
  fillFrame?: FillFrame | null;
  onDropFillFrame?: () => void;
  /** The canvas whose page is on screen, if one is: only there can a fill be confirmed. */
  canvasOnScreen?: string | null;
}) {
  const [capabilities, setCapabilities] = useState<AgentCapabilities | null>(
    () => agentCache.capabilities,
  );
  const [sessions, setSessions] = useState<AgentSessionSummary[]>(() => agentCache.sessions);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(
    () => agentCache.activeSessionId,
  );
  const kept = useKeptConversations(currentPaperId);
  const [messages, setMessages] = useState<AgentMessage[]>(() =>
    agentCache.activeSessionId
      ? agentCache.messagesBySession.get(agentCache.activeSessionId) || []
      : [],
  );
  const [visibleCount, setVisibleCount] = useState(10);
  const [loadingSession, setLoadingSession] = useState(false);
  const [input, setInput] = useState(() => agentCache.draftInput);
  const [sending, setSending] = useState(false);
  const [streamingMsgId, setStreamingMsgId] = useState<string | null>(null);
  const [error, setError] = useState('');
  const [actingProposalIds, setActingProposalIds] = useState<Set<string>>(() => new Set());
  const [queuingUrls, setQueuingUrls] = useState<Set<string>>(() => new Set());
  const [queuedUrls, setQueuedUrls] = useState<Set<string>>(() => new Set());
  const [confirmDeleteSession, setConfirmDeleteSession] = useState(false);
  /** Per fill proposal, the excerpts still ticked; one not in here has all of them. */
  const [ticked, setTicked] = useState<Map<string, Set<string>>>(() => new Map());
  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  const endRef = useRef<HTMLDivElement | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const pendingDeltaRef = useRef('');
  const deltaRafRef = useRef<number | null>(null);
  const loadAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
      loadAbortRef.current?.abort();
      if (deltaRafRef.current !== null) {
        window.cancelAnimationFrame(deltaRafRef.current);
      }
    };
  }, []);

  useEffect(() => {
    if (visibleCount >= messages.length) return;
    const id = window.requestAnimationFrame(() => {
      setVisibleCount((prev) => Math.min(messages.length, prev + 12));
    });
    return () => window.cancelAnimationFrame(id);
  }, [visibleCount, messages.length]);

  useEffect(() => {
    setConfirmDeleteSession(false);
  }, [activeSessionId]);

  // Asked from a frame (#57): the input starts with what to look for, ready to go on with. Each
  // press of 「寻之填框…」 is a new object, so pressing it again starts the input again.
  useEffect(() => {
    if (!fillFrame) return;
    const prompt = fillPrompt(fillFrame.frameTitle);
    agentCache.draftInput = prompt;
    setInput(prompt);
    window.requestAnimationFrame(() => {
      const field = inputRef.current;
      if (!field) return;
      field.focus();
      field.setSelectionRange(prompt.length, prompt.length);
    });
  }, [fillFrame]);

  useEffect(() => {
    if (!confirmDeleteSession) return;
    const id = window.setTimeout(() => setConfirmDeleteSession(false), 3000);
    return () => window.clearTimeout(id);
  }, [confirmDeleteSession]);

  const loadSession = useCallback(async (sid: string) => {
    abortRef.current?.abort();
    loadAbortRef.current?.abort();
    const controller = new AbortController();
    loadAbortRef.current = controller;

    agentCache.activeSessionId = sid;
    setActiveSessionId(sid);
    setVisibleCount(10);
    setError('');

    const cached = agentCache.messagesBySession.get(sid);
    if (cached) {
      setMessages(cached);
      setLoadingSession(false);
    } else {
      setLoadingSession(true);
    }

    try {
      const data = await api<{ session: AgentSessionSummary; messages: AgentMessage[] }>(
        `/agent/sessions/${encodeURIComponent(sid)}`,
        { signal: controller.signal },
      );
      if (controller.signal.aborted) return;
      agentCache.messagesBySession.set(sid, data.messages);
      if (agentCache.activeSessionId === sid) {
        setMessages(data.messages);
      }
    } catch (failure) {
      if (!controller.signal.aborted) {
        setError((failure as Error).message);
      }
    } finally {
      if (loadAbortRef.current === controller) {
        loadAbortRef.current = null;
        setLoadingSession(false);
      }
    }
  }, []);

  const refreshBootstrap = useCallback(async () => {
    try {
      const [caps, list] = await Promise.all([
        api<AgentCapabilities>('/agent/capabilities'),
        api<AgentSessionSummary[]>('/agent/sessions'),
      ]);
      agentCache.capabilities = caps;
      agentCache.sessions = list;
      agentCache.bootstrapped = true;
      setCapabilities(caps);
      setSessions(list);
      if (
        agentCache.activeSessionId &&
        !list.some((item) => item.id === agentCache.activeSessionId)
      ) {
        agentCache.activeSessionId = null;
        setActiveSessionId(null);
        setMessages([]);
      } else if (
        agentCache.activeSessionId &&
        !agentCache.messagesBySession.has(agentCache.activeSessionId)
      ) {
        void loadSession(agentCache.activeSessionId);
      }
    } catch (failure) {
      setError((failure as Error).message);
    }
  }, [loadSession]);

  useEffect(() => {
    void refreshBootstrap();
  }, [refreshBootstrap]);

  useEffect(() => {
    const onSettingsChanged = () => {
      api<AgentCapabilities>('/agent/capabilities')
        .then((caps) => {
          agentCache.capabilities = caps;
          setCapabilities(caps);
        })
        .catch(() => undefined);
    };
    window.addEventListener(AI_SETTINGS_EVENT, onSettingsChanged);
    return () => window.removeEventListener(AI_SETTINGS_EVENT, onSettingsChanged);
  }, []);

  function openModelSettings() {
    window.dispatchEvent(new CustomEvent(OPEN_SETTINGS_EVENT, { detail: { section: 'models' } }));
  }

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: streamingMsgId ? 'auto' : 'smooth', block: 'end' });
  }, [messages.length, sending, streamingMsgId]);

  function startNewSession() {
    abortRef.current?.abort();
    loadAbortRef.current?.abort();
    agentCache.activeSessionId = null;
    setActiveSessionId(null);
    setMessages([]);
    setVisibleCount(10);
    setError('');
  }

  async function removeCurrentSession() {
    if (!activeSessionId) return;
    const deletingId = activeSessionId;
    abortRef.current?.abort();
    loadAbortRef.current?.abort();
    setConfirmDeleteSession(false);
    setError('');
    try {
      await api(`/agent/sessions/${encodeURIComponent(deletingId)}`, { method: 'DELETE' });
      agentCache.messagesBySession.delete(deletingId);
      const remaining = sessions.filter((s) => s.id !== deletingId);
      agentCache.sessions = remaining;
      setSessions(remaining);
      agentCache.activeSessionId = null;
      setActiveSessionId(null);
      setMessages([]);
    } catch (failure) {
      setError((failure as Error).message);
    }
  }

  async function sendMessage(textToSend?: string) {
    const prompt = (textToSend ?? input).trim();
    if (!prompt || sending) return;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    setSending(true);
    setError('');
    if (!textToSend) {
      agentCache.draftInput = '';
      setInput('');
    }
    pendingDeltaRef.current = '';
    if (deltaRafRef.current !== null) {
      window.cancelAnimationFrame(deltaRafRef.current);
      deltaRafRef.current = null;
    }

    const nowTs = Date.now() / 1000;
    const optimisticUser: AgentMessage = {
      id: `local-user-${Date.now()}`,
      session_id: activeSessionId || 'pending',
      role: 'user',
      content: prompt,
      trace: [],
      cited_papers: [],
      external_papers: [],
      proposals: [],
      model_label: '',
      created_at: nowTs,
    };
    const streamingAssistantId = `local-assistant-${Date.now()}`;
    const streamingAssistant: AgentMessage = {
      id: streamingAssistantId,
      session_id: activeSessionId || 'pending',
      role: 'assistant',
      content: '',
      trace: [],
      cited_papers: [],
      external_papers: [],
      proposals: [],
      model_label: '',
      created_at: nowTs + 0.001,
    };
    setStreamingMsgId(streamingAssistantId);
    setMessages((prev) => [...prev, optimisticUser, streamingAssistant]);

    const requestBody = JSON.stringify({
      session_id: activeSessionId,
      message: prompt,
      current_paper_id: currentPaperId,
      ...(fillFrame
        ? { topic_frame: { space_id: fillFrame.spaceId, frame_id: fillFrame.frameId } }
        : {}),
    });

    const fallbackToJsonChat = async () =>
      api<{ session: AgentSessionSummary; message: AgentMessage }>('/agent/chat', {
        method: 'POST',
        body: requestBody,
        signal: controller.signal,
      });

    try {
      let finalResult: {
        session: AgentSessionSummary;
        message: AgentMessage;
        interrupted?: boolean;
        error_detail?: string;
      } | null = null;

      const response = await fetch('/api/agent/chat/stream', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Accept: 'text/event-stream',
        },
        body: requestBody,
        signal: controller.signal,
      });

      if (response.status === 404 || response.status === 405) {
        finalResult = await fallbackToJsonChat();
      } else if (!response.ok) {
        const body = await response
          .json()
          .catch(() => ({ detail: `请求失败 (${response.status})` }));
        throw new ApiError(response.status, body.detail);
      } else {
        const contentType = (response.headers.get('content-type') || '').toLowerCase();
        if (!contentType.includes('text/event-stream') || !response.body) {
          if (contentType.includes('application/json')) {
            const maybeJson = (await response.json().catch(() => null)) as {
              session?: AgentSessionSummary;
              message?: AgentMessage;
            } | null;
            if (maybeJson?.session && maybeJson?.message) {
              finalResult = { session: maybeJson.session, message: maybeJson.message };
            } else {
              finalResult = await fallbackToJsonChat();
            }
          } else {
            finalResult = await fallbackToJsonChat();
          }
        } else {
          const reader = response.body.getReader();
          const decoder = new TextDecoder();
          let buffer = '';

          const flushPendingDelta = () => {
            if (deltaRafRef.current !== null) {
              window.cancelAnimationFrame(deltaRafRef.current);
              deltaRafRef.current = null;
            }
            const chunk = pendingDeltaRef.current;
            if (!chunk) return;
            pendingDeltaRef.current = '';
            setMessages((prev) =>
              prev.map((m) =>
                m.id === streamingAssistantId ? { ...m, content: m.content + chunk } : m,
              ),
            );
          };

          const handleFrame = (rawFrame: string) => {
            const lines = rawFrame.split('\n');
            let eventType = 'message';
            const dataLines: string[] = [];
            for (const line of lines) {
              if (!line || line.startsWith(':')) continue;
              if (line.startsWith('event:')) {
                eventType = line.slice(6).trim();
              } else if (line.startsWith('data:')) {
                dataLines.push(line.slice(5).trimStart());
              }
            }
            if (dataLines.length === 0) return;
            const parsed = JSON.parse(dataLines.join('\n')) as Record<string, unknown>;
            if (eventType === 'trace') {
              const item = parsed as unknown as ToolTraceItem;
              setMessages((prev) =>
                prev.map((m) =>
                  m.id === streamingAssistantId ? { ...m, trace: [...m.trace, item] } : m,
                ),
              );
            } else if (eventType === 'delta') {
              const delta = typeof parsed.delta === 'string' ? parsed.delta : '';
              if (delta) {
                pendingDeltaRef.current += delta;
                if (deltaRafRef.current === null) {
                  deltaRafRef.current = window.requestAnimationFrame(() => {
                    deltaRafRef.current = null;
                    flushPendingDelta();
                  });
                }
              }
            } else if (eventType === 'done') {
              flushPendingDelta();
              finalResult = parsed as unknown as {
                session: AgentSessionSummary;
                message: AgentMessage;
              };
            } else if (eventType === 'error') {
              flushPendingDelta();
              const detail =
                typeof parsed.detail === 'string' ? serverText(parsed.detail) : '寻之请求失败';
              throw new Error(detail);
            }
          };

          while (true) {
            const { value, done } = await reader.read();
            if (value) {
              buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n');
              let sepIdx = buffer.indexOf('\n\n');
              while (sepIdx !== -1) {
                const frame = buffer.slice(0, sepIdx);
                buffer = buffer.slice(sepIdx + 2);
                if (frame.trim()) {
                  handleFrame(frame);
                }
                sepIdx = buffer.indexOf('\n\n');
              }
            }
            if (done) {
              buffer += decoder.decode().replace(/\r\n/g, '\n');
              if (buffer.trim()) {
                handleFrame(buffer.trim());
              }
              flushPendingDelta();
              break;
            }
          }
        }
      }

      if (!finalResult) {
        throw new Error('流式响应提前结束，未收到完整答复');
      }

      const resolved = finalResult;
      if (resolved.interrupted && resolved.error_detail) {
        setError(resolved.error_detail);
      }
      agentCache.activeSessionId = resolved.session.id;
      setActiveSessionId(resolved.session.id);
      setVisibleCount((prev) => prev + 2);
      setMessages((prev) => {
        const next = [
          ...prev.filter((m) => m.id !== optimisticUser.id && m.id !== streamingAssistantId),
          { ...optimisticUser, session_id: resolved.session.id },
          resolved.message,
        ];
        agentCache.messagesBySession.set(resolved.session.id, next);
        return next;
      });
      api<AgentSessionSummary[]>('/agent/sessions')
        .then((list) => {
          agentCache.sessions = list;
          setSessions(list);
        })
        .catch(() => undefined);
    } catch (failure) {
      const isAbort = (failure as Error).name === 'AbortError';
      const detail = (failure as Error).message || '寻之请求失败';
      if (!isAbort) {
        setError(detail);
      }
      setMessages((prev) => {
        const target = prev.find((m) => m.id === streamingAssistantId);
        const hasPartialProgress =
          !isAbort && target && (target.trace.length > 0 || target.content.trim().length > 0);
        if (hasPartialProgress) {
          return prev.map((m) =>
            m.id === streamingAssistantId
              ? {
                  ...m,
                  content: m.content.trim()
                    ? `${m.content.trim()}\n\n---\n⚠️ 请求中断：${detail}`
                    : `⚠️ 本轮请求中断：${detail}\n\n（已保留上方 ${m.trace.length} 步检索轨迹供排查。）`,
                }
              : m,
          );
        }
        return prev.filter((m) => m.id !== optimisticUser.id && m.id !== streamingAssistantId);
      });
      if (!textToSend) {
        agentCache.draftInput = prompt;
        setInput(prompt);
      }
    } finally {
      pendingDeltaRef.current = '';
      if (deltaRafRef.current !== null) {
        window.cancelAnimationFrame(deltaRafRef.current);
        deltaRafRef.current = null;
      }
      if (abortRef.current === controller) {
        abortRef.current = null;
      }
      setStreamingMsgId(null);
      setSending(false);
    }
  }

  function updateProposalInMessages(updated: ActionProposal) {
    setMessages((prev) => {
      const next = prev.map((msg) =>
        msg.proposals.length === 0
          ? msg
          : {
              ...msg,
              proposals: msg.proposals.map((p) =>
                p.proposal_id === updated.proposal_id ? updated : p,
              ),
            },
      );
      if (agentCache.activeSessionId) {
        agentCache.messagesBySession.set(agentCache.activeSessionId, next);
      }
      return next;
    });
  }

  async function confirmProposal(proposalId: string, keep?: string[]) {
    setActingProposalIds((prev) => new Set(prev).add(proposalId));
    setError('');
    try {
      const res = await api<ProposalConfirmResponse>(
        `/agent/proposals/${encodeURIComponent(proposalId)}/confirm`,
        { method: 'POST', ...(keep ? { body: JSON.stringify({ keep }) } : {}) },
      );
      updateProposalInMessages(res.proposal);
      if (res.proposal.action_type === 'fill_topic_frame') {
        frameFilled({ spaceId: String(res.proposal.payload.space_id ?? '') });
      }
      if (res.organization_changed) onOrganizationChanged();
      if (res.papers_changed) onPapersChanged();
      if (
        res.proposal.action_type === 'build_object_canvas' ||
        Boolean(res.proposal.result?.paper_id)
      ) {
        const resultObj = res.proposal.result ?? {};
        const resultPaperId =
          typeof resultObj.paper_id === 'string'
            ? resultObj.paper_id
            : typeof res.proposal.payload?.paper_id === 'string'
              ? res.proposal.payload.paper_id
              : undefined;
        window.dispatchEvent(
          new CustomEvent('xuntu:reading-guide-updated', {
            detail: {
              ...resultObj,
              paperId: resultPaperId,
              paper_id: resultPaperId,
              actionType: res.proposal.action_type,
            },
          }),
        );
      }
      if (
        res.proposal.action_type === 'subscribe_rss_feed' ||
        res.proposal.action_type === 'save_rss_entries' ||
        res.proposal.action_type === 'follow_up_rss_entries'
      ) {
        emitRssChanged();
      }
      if (res.proposal.action_type === 'save_latex_macros') {
        window.dispatchEvent(new Event(LATEX_MACROS_CHANGED));
      }
      if (res.web_jobs && res.web_jobs.length > 0 && onWebJobQueued) {
        for (const job of res.web_jobs) onWebJobQueued(job);
      }
      api<AgentSessionSummary[]>('/agent/sessions')
        .then(setSessions)
        .catch(() => undefined);
    } catch (failure) {
      setError((failure as Error).message);
      if (activeSessionId) void loadSession(activeSessionId);
    } finally {
      setActingProposalIds((prev) => {
        const next = new Set(prev);
        next.delete(proposalId);
        return next;
      });
    }
  }

  async function dismissProposal(proposalId: string) {
    setActingProposalIds((prev) => new Set(prev).add(proposalId));
    setError('');
    try {
      const res = await api<{ proposal: ActionProposal }>(
        `/agent/proposals/${encodeURIComponent(proposalId)}/dismiss`,
        { method: 'POST' },
      );
      updateProposalInMessages(res.proposal);
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setActingProposalIds((prev) => {
        const next = new Set(prev);
        next.delete(proposalId);
        return next;
      });
    }
  }

  async function quickQueueExternal(card: ExternalPaperCard) {
    const targetUrl =
      card.source === 'arxiv'
        ? card.pdf_url || card.landing_url || card.html_url
        : card.html_url || card.landing_url || card.pdf_url;
    if (!targetUrl) return;
    setQueuingUrls((prev) => new Set(prev).add(targetUrl));
    setError('');
    try {
      const job = await api<WebImportJob>('/web/import-url', {
        method: 'POST',
        body: JSON.stringify({
          url: targetUrl,
          title: card.title,
          archive_images: true,
        }),
      });
      setQueuedUrls((prev) => new Set(prev).add(targetUrl));
      onWebJobQueued?.(job);
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setQueuingUrls((prev) => {
        const next = new Set(prev);
        next.delete(targetUrl);
        return next;
      });
    }
  }

  const handleCitationClick = useCallback(
    (msg: AgentMessage, cite: RichCitationRef) => {
      let targetPaperId: string | null;
      if (
        currentPaperId &&
        (msg.cited_papers.length === 0 || msg.cited_papers.some((c) => c.id === currentPaperId))
      ) {
        targetPaperId = currentPaperId;
      } else if (cite.kind === 'page' && cite.page !== undefined) {
        targetPaperId =
          msg.cited_papers.find((c) => c.page === cite.page)?.id ??
          currentPaperId ??
          msg.cited_papers[0]?.id ??
          null;
      } else {
        targetPaperId = currentPaperId ?? msg.cited_papers[0]?.id ?? null;
      }

      if (!targetPaperId) return;
      if (onJumpToCitation) {
        onJumpToCitation(targetPaperId, cite);
      } else if (targetPaperId !== currentPaperId) {
        onOpenPaper(targetPaperId);
      }

      window.dispatchEvent(
        new CustomEvent('xuntu:reader-citation-jump', {
          detail: {
            paperId: targetPaperId,
            kind: cite.kind,
            page: cite.page,
            label: cite.label,
          },
        }),
      );
    },
    [currentPaperId, onJumpToCitation, onOpenPaper],
  );

  return (
    <aside
      className="pi-agent-drawer"
      data-card-surface="panel"
      aria-label="寻之科研助手"
      onKeyDown={(event) => {
        if (
          (event.ctrlKey || event.metaKey) &&
          !event.altKey &&
          !event.shiftKey &&
          event.key.toLowerCase() === 'j'
        ) {
          return;
        }
        event.stopPropagation();
      }}
    >
      <header className="pi-agent-head">
        <div className="pi-agent-head-main">
          <span className="pi-agent-head-brand">
            {xunzhiShown ? <XunzhiHead size={18} /> : <XunzhiMark size={18} />}
            <strong>寻之</strong>
          </span>
          <button
            type="button"
            className={`pi-agent-model-pill${capabilities?.configured ? '' : ' is-unconfigured'}`}
            title={
              capabilities?.configured
                ? `当前模型：${capabilities.model_label}（点击去「设置 → 模型与助手」切换）`
                : capabilities?.error || '点击打开设置配置模型'
            }
            onClick={openModelSettings}
          >
            {capabilities
              ? capabilities.configured
                ? capabilities.profile_name || capabilities.model_label
                : '未配置模型 · 去设置'
              : '连接中…'}
          </button>
        </div>
        <div className="pi-agent-head-controls">
          <select
            aria-label="选择历史对话"
            value={activeSessionId || ''}
            onChange={(event) => {
              const sid = event.target.value;
              if (sid) {
                void loadSession(sid);
              } else {
                startNewSession();
              }
            }}
          >
            <option value="">新对话</option>
            {sessions.map((s) => (
              <option key={s.id} value={s.id}>
                {serverText(s.title)}
              </option>
            ))}
          </select>
          <button
            type="button"
            className="pi-agent-icon-btn"
            onClick={startNewSession}
            title="新建对话"
            aria-label="新建对话"
          >
            +
          </button>
          {activeSessionId && (
            <button
              type="button"
              className={`pi-agent-icon-btn${confirmDeleteSession ? ' is-danger-arm' : ''}`}
              onClick={() => {
                if (confirmDeleteSession) {
                  void removeCurrentSession();
                } else {
                  setConfirmDeleteSession(true);
                }
              }}
              title={confirmDeleteSession ? '再次点击确认删除当前对话' : '删除当前对话'}
              aria-label={confirmDeleteSession ? '确认删除当前对话' : '删除当前对话'}
            >
              {confirmDeleteSession ? (
                '确认删除'
              ) : (
                <svg
                  width="14"
                  height="14"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.9"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  aria-hidden="true"
                >
                  <path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14" />
                </svg>
              )}
            </button>
          )}
          <button
            type="button"
            className="pi-agent-icon-btn"
            onClick={onClose}
            title="收起寻之"
            aria-label="关闭寻之"
          >
            ×
          </button>
        </div>
        {xunzhiShown && onOpenFootprints && <XunzhiCartRow onOpenFootprints={onOpenFootprints} />}
      </header>

      <div className="pi-agent-body">
        {loadingSession && <p className="pi-agent-muted">正在加载历史对话…</p>}

        {!loadingSession && messages.length === 0 && (
          <div className="pi-agent-empty">
            <div className="pi-agent-empty-brand">
              {xunzhiShown ? <XunzhiHead size={22} /> : <XunzhiMark size={22} />}
              <div>
                <strong>寻之 · 本地科研精读助手</strong>
                <small>所有改动先预览提案，确认后执行</small>
              </div>
            </div>
            <p className="pi-agent-packs">
              支持：
              {capabilities && capabilities.packs.length > 0
                ? capabilities.packs.map((pack) => serverText(pack.title)).join(' · ')
                : '文献检索 · 外部发现 · 订阅跟进 · PI 导师审稿'}
            </p>
            {capabilities && !capabilities.configured && (
              <button type="button" className="pi-agent-config-btn" onClick={openModelSettings}>
                前往「设置 → 模型与助手」配置或选择模型
              </button>
            )}
            <div className="pi-agent-starters">
              {STARTER_PROMPTS.map((prompt) => (
                <button
                  key={prompt}
                  type="button"
                  className="pi-agent-starter-btn"
                  disabled={!capabilities?.configured || sending}
                  onClick={() => void sendMessage(prompt)}
                >
                  {prompt}
                </button>
              ))}
            </div>
          </div>
        )}

        {messages.length > visibleCount && (
          <div className="pi-agent-muted">
            正在加载更早 {messages.length - visibleCount} 条消息…
          </div>
        )}

        {messages.slice(Math.max(0, messages.length - visibleCount)).map((msg) => (
          <div
            key={msg.id}
            className={`pi-agent-msg ${msg.role === 'user' ? 'is-user' : 'is-assistant'}${
              msg.id === streamingMsgId ? ' is-streaming' : ''
            }`}
          >
            {msg.role === 'user' ? (
              <div className="pi-agent-user-bubble">{msg.content}</div>
            ) : (
              <div className="pi-agent-assistant-block">
                {msg.trace.length > 0 && (
                  <details
                    className="pi-agent-trace"
                    open={msg.id === streamingMsgId ? true : undefined}
                  >
                    <summary>检索与工具过程（{msg.trace.length} 步）</summary>
                    <ul>
                      {msg.trace.map((item, idx) => (
                        <li key={`${item.tool_name}-${idx}`}>
                          <span
                            className={`pi-agent-trace-dot ${item.status === 'error' ? 'is-error' : 'is-ok'}`}
                          />
                          <strong>{serverText(item.label)}</strong>
                          <span>{serverText(item.summary)}</span>
                        </li>
                      ))}
                    </ul>
                  </details>
                )}

                {msg.content && (
                  <RichMarkdownView
                    content={msg.content}
                    className="pi-agent-text"
                    onCitationClick={
                      currentPaperId || msg.cited_papers.length > 0
                        ? (cite) => handleCitationClick(msg, cite)
                        : undefined
                    }
                  />
                )}
                {currentPaperId && msg.content && !msg.id.startsWith('local-') && (
                  <KeepButton
                    paperId={currentPaperId}
                    paperTitle={currentPaperTitle}
                    messageId={msg.id}
                    keptId={kept.find((item) => item.message_id === msg.id)?.id}
                    onError={setError}
                  />
                )}
                {msg.id === streamingMsgId && !msg.content && (
                  <div className="pi-agent-thinking">寻之正在调用工具检索与整理中…</div>
                )}

                {msg.cited_papers.length > 0 && (
                  <div className="pi-agent-section">
                    <div className="pi-agent-section-title">引用本地文献</div>
                    <div className="pi-agent-card-list">
                      {msg.cited_papers.map((card) => (
                        <button
                          key={card.id}
                          type="button"
                          className="pi-agent-cited-card"
                          onClick={() => onOpenPaper(card.id)}
                        >
                          <div className="pi-agent-card-top">
                            <span className="pi-agent-badge">
                              {card.source_kind === 'web' ? 'WEB' : 'PDF'}
                            </span>
                            <strong>{card.title}</strong>
                            {card.page != null && (
                              <span className="pi-agent-page-pill">P.{card.page}</span>
                            )}
                          </div>
                          {card.collection_names.length > 0 && (
                            <div className="pi-agent-card-tags">
                              {card.collection_names.join(' · ')}
                            </div>
                          )}
                          {card.snippet && (
                            <div className="pi-agent-card-snippet">{card.snippet}</div>
                          )}
                        </button>
                      ))}
                    </div>
                  </div>
                )}

                {msg.external_papers.length > 0 && (
                  <div className="pi-agent-section">
                    <div className="pi-agent-section-title">外部学术发现</div>
                    <div className="pi-agent-card-list">
                      {msg.external_papers.map((card) => {
                        const targetUrl =
                          card.source === 'arxiv'
                            ? card.pdf_url || card.landing_url || card.html_url
                            : card.html_url || card.landing_url || card.pdf_url;
                        const isQueuing = targetUrl ? queuingUrls.has(targetUrl) : false;
                        const isQueued = targetUrl ? queuedUrls.has(targetUrl) : false;
                        return (
                          <div
                            key={`${card.source}:${card.external_id}`}
                            className="pi-agent-external-card"
                          >
                            <div className="pi-agent-card-top">
                              <span className="pi-agent-badge">
                                {card.source === 'arxiv' ? 'arXiv' : 'OpenAlex'}
                              </span>
                              <strong>{card.title}</strong>
                            </div>
                            <div className="pi-agent-ext-meta">
                              {[
                                card.published,
                                card.venue,
                                card.cited_by_count != null ? `引用 ${card.cited_by_count}` : null,
                              ]
                                .filter(Boolean)
                                .join(' · ')}
                            </div>
                            {card.authors.length > 0 && (
                              <div className="pi-agent-ext-authors">
                                {card.authors.slice(0, 4).join(', ')}
                                {card.authors.length > 4 ? ' 等' : ''}
                              </div>
                            )}
                            {card.abstract && (
                              <div className="pi-agent-card-snippet">{card.abstract}</div>
                            )}
                            <div className="pi-agent-ext-actions">
                              {card.already_in_library && card.library_paper_id ? (
                                <button
                                  type="button"
                                  className="pi-agent-small-btn"
                                  onClick={() => onOpenPaper(card.library_paper_id!)}
                                >
                                  已在库中 · 打开
                                </button>
                              ) : targetUrl ? (
                                <button
                                  type="button"
                                  className="pi-agent-small-btn is-primary"
                                  disabled={isQueuing || isQueued}
                                  onClick={() => void quickQueueExternal(card)}
                                >
                                  {isQueued
                                    ? '已加入抓取队列'
                                    : isQueuing
                                      ? '提交中…'
                                      : card.source === 'arxiv' ||
                                          (targetUrl && /arxiv\.org\//i.test(targetUrl))
                                        ? 'PDF + HTML 入库'
                                        : card.html_url
                                          ? '抓取 HTML 入库'
                                          : '抓取入库'}
                                </button>
                              ) : null}
                              {(card.landing_url || targetUrl) && (
                                <a
                                  href={card.landing_url || targetUrl || '#'}
                                  target="_blank"
                                  rel="noreferrer"
                                  className="pi-agent-ext-link"
                                >
                                  原文页面
                                </a>
                              )}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}

                {msg.proposals.length > 0 && (
                  <div className="pi-agent-section">
                    <div className="pi-agent-section-title">待确认操作建议</div>
                    <div className="pi-agent-card-list">
                      {msg.proposals.map((prop) => {
                        const busy = actingProposalIds.has(prop.proposal_id);
                        return (
                          <div
                            key={prop.proposal_id}
                            className={`pi-agent-proposal-card is-${prop.status}`}
                          >
                            <div className="pi-agent-proposal-head">
                              <strong>{serverText(prop.title)}</strong>
                              <span className={`pi-agent-status-pill is-${prop.status}`}>
                                {proposalStatusText(prop.status)}
                              </span>
                            </div>
                            <p className="pi-agent-proposal-summary">{serverText(prop.summary)}</p>
                            {prop.action_type === 'fill_topic_frame' ? (
                              <FillProposal
                                proposal={prop}
                                busy={busy}
                                canvasOnScreen={canvasOnScreen}
                                kept={ticked.get(prop.proposal_id)}
                                onTick={(next) =>
                                  setTicked((all) => new Map(all).set(prop.proposal_id, next))
                                }
                                onConfirm={(keep) => void confirmProposal(prop.proposal_id, keep)}
                                onDismiss={() => void dismissProposal(prop.proposal_id)}
                                onOpenSource={(paperId, page) =>
                                  page !== null && onJumpToCitation
                                    ? onJumpToCitation(paperId, {
                                        kind: 'page',
                                        page,
                                        label: `p.${page}`,
                                      })
                                    : onOpenPaper(paperId)
                                }
                              />
                            ) : (
                              <ProposalPayloadPreview proposal={prop} />
                            )}
                            {prop.error && (
                              <div className="pi-agent-proposal-err">{serverText(prop.error)}</div>
                            )}
                            {prop.status === 'pending' &&
                              prop.action_type !== 'fill_topic_frame' && (
                                <div className="pi-agent-proposal-actions">
                                  <button
                                    type="button"
                                    className="pi-agent-small-btn is-primary"
                                    disabled={busy}
                                    onClick={() => void confirmProposal(prop.proposal_id)}
                                  >
                                    {busy ? '执行中…' : '确认执行'}
                                  </button>
                                  <button
                                    type="button"
                                    className="pi-agent-small-btn"
                                    disabled={busy}
                                    onClick={() => void dismissProposal(prop.proposal_id)}
                                  >
                                    取消
                                  </button>
                                </div>
                              )}
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        ))}

        <div ref={endRef} />
      </div>

      <footer className="pi-agent-foot">
        {currentPaperId && (
          <div className="pi-agent-context-pill" title={currentPaperTitle || currentPaperId}>
            当前阅读：{currentPaperTitle || currentPaperId}
          </div>
        )}
        {fillFrame && (
          <div className="pi-agent-context-pill is-fill" title={fillFrame.spaceTitle}>
            <span>填框：{fillFrame.frameTitle}</span>
            <button type="button" aria-label="不再填这个框" onClick={() => onDropFillFrame?.()}>
              ×
            </button>
          </div>
        )}
        {error && (
          <div className="pi-agent-error" role="alert">
            <span>{error}</span>
            <button type="button" onClick={() => setError('')} aria-label="清除错误提示">
              ×
            </button>
          </div>
        )}
        {capabilities && !capabilities.configured && (
          <div className="pi-agent-warn">
            {capabilities.error || '请先在右上角「设置」配置模型后使用寻之'}
          </div>
        )}
        <div className="pi-agent-composer">
          <textarea
            ref={inputRef}
            rows={2}
            value={input}
            placeholder="输入检索需求、分类整理目标或 arXiv 发现指令（Enter 发送）…"
            disabled={sending || (capabilities !== null && !capabilities.configured)}
            onChange={(event) => {
              const next = event.target.value;
              agentCache.draftInput = next;
              setInput(next);
            }}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault();
                void sendMessage();
              }
            }}
          />
          <button
            type="button"
            className="pi-agent-send-btn"
            disabled={
              sending || !input.trim() || (capabilities !== null && !capabilities.configured)
            }
            onClick={() => void sendMessage()}
          >
            {sending ? '处理中' : '发送'}
          </button>
        </div>
      </footer>
    </aside>
  );
}
