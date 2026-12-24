import { useEffect, useRef, useState, type CSSProperties } from 'react';
import { api } from '../app/api';
import { syncInboxPopoverPosition } from './popover-position';
import {
  SCHEDULER_INTERVAL_OPTIONS,
  formatCompactTimestamp,
  formatCountdown,
  formatFullTimestamp,
  formatRssCollectNotice,
  type RssCollectRunResult,
} from './rss-inbox-state';
import type { RssFeedsResponse } from './rss-types';
import '../ui/popover.css';
import './rss-header-actions.css';

function TimerClockIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <circle cx="8" cy="8.5" r="5.5" stroke="currentColor" strokeWidth="1.4" />
      <path
        d="M8 5.5v3.2l2.1 1.3M6.2 1.8h3.6"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export function RssHeaderActions({
  rssSummary,
  onFeedsChanged,
  onCollected,
  onNotice,
  onError,
  onOpenManage,
}: {
  rssSummary: RssFeedsResponse;
  onFeedsChanged: () => void;
  onCollected: () => void;
  onNotice: (text: string) => void;
  onError: (text: string) => void;
  onOpenManage: () => void;
}) {
  const scheduler = rssSummary.scheduler;
  const globalMinutes = scheduler?.default_interval_minutes ?? 360;

  const [runningCollect, setRunningCollect] = useState(false);
  const [schedulerBusy, setSchedulerBusy] = useState(false);
  const [nowSec, setNowSec] = useState(() => Math.floor(Date.now() / 1000));
  const timerPopoverRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const id = window.setInterval(() => {
      setNowSec(Math.floor(Date.now() / 1000));
    }, 1000);
    return () => window.clearInterval(id);
  }, []);

  const countdownLabel = scheduler?.enabled
    ? formatCountdown(scheduler.next_due_at, nowSec)
    : '已暂停';

  async function updateSchedulerConfig(patch: {
    enabled?: boolean;
    default_interval_minutes?: number;
  }) {
    if (schedulerBusy) return;
    setSchedulerBusy(true);
    onError('');
    try {
      await api<RssFeedsResponse>('/rss/scheduler', {
        method: 'PUT',
        body: JSON.stringify(patch),
      });
      onNotice('已更新后台定时搜集配置与时间戳。');
      onFeedsChanged();
    } catch (failure) {
      onError((failure as Error).message);
    } finally {
      setSchedulerBusy(false);
    }
  }

  async function runCollectNow(forceAll: boolean) {
    if (runningCollect) return;
    setRunningCollect(true);
    onError('');
    try {
      const res = await api<RssCollectRunResult>('/rss/scheduler/run', {
        method: 'POST',
        body: JSON.stringify({ force_all: forceAll }),
      });
      timerPopoverRef.current?.hidePopover?.();
      onNotice(formatRssCollectNotice(res, forceAll));
      onFeedsChanged();
      onCollected();
    } catch (failure) {
      onError((failure as Error).message);
    } finally {
      setRunningCollect(false);
    }
  }

  return (
    <>
      <div className="library-actions inbox-actions">
        <button
          type="button"
          className="button inbox-timer-trigger"
          style={{ anchorName: '--rss-timer-trigger' } as CSSProperties}
          popoverTarget="rss-timer-popover"
          onClick={(event) =>
            syncInboxPopoverPosition(timerPopoverRef.current, event.currentTarget, 316, 300)
          }
        >
          <TimerClockIcon />
          <span>{scheduler?.enabled ? '定时搜集' : '定时已暂停'}</span>
          <strong className="inbox-timer-countdown">{countdownLabel}</strong>
        </button>

        <button type="button" className="button primary" onClick={onOpenManage}>
          管理订阅与热榜
        </button>
      </div>

      <div
        id="rss-timer-popover"
        ref={timerPopoverRef}
        popover="auto"
        className="anchored-popover inbox-timer-popover"
        aria-label="订阅信箱内置定时器"
      >
        <div className="inbox-timer-popover-head">
          <strong>内置搜集定时器（Scheduler）</strong>
          <span>{scheduler?.enabled ? '自动运行中' : '已暂停'}</span>
        </div>

        <label className="inbox-timer-switch">
          <input
            type="checkbox"
            checked={Boolean(scheduler?.enabled)}
            disabled={schedulerBusy}
            onChange={(event) => void updateSchedulerConfig({ enabled: event.target.checked })}
          />
          <span>启用后台自动定时搜集</span>
        </label>

        <label className="app-field">
          <span>全局默认搜集周期</span>
          <select
            value={globalMinutes}
            disabled={schedulerBusy}
            onChange={(event) =>
              void updateSchedulerConfig({ default_interval_minutes: Number(event.target.value) })
            }
          >
            {SCHEDULER_INTERVAL_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </label>

        <dl className="inbox-timer-facts">
          <div>
            <dt>上次搜集</dt>
            <dd title={formatFullTimestamp(scheduler?.last_run_at)}>
              {formatCompactTimestamp(scheduler?.last_run_at)} · 新增{' '}
              {scheduler?.last_run_added ?? 0} 条
            </dd>
          </div>
          <div>
            <dt>下次触发</dt>
            <dd title={formatFullTimestamp(scheduler?.next_due_at)}>
              {scheduler?.enabled
                ? `${formatCompactTimestamp(scheduler?.next_due_at)}（${countdownLabel}）`
                : '已暂停'}
            </dd>
          </div>
          <div>
            <dt>整理配置</dt>
            <dd title={formatFullTimestamp(scheduler?.configured_at)}>
              {formatCompactTimestamp(scheduler?.configured_at)}
            </dd>
          </div>
        </dl>

        <div className="inbox-timer-popover-actions">
          <button
            type="button"
            className="button small primary"
            disabled={runningCollect}
            onClick={() => void runCollectNow(false)}
          >
            {runningCollect ? '搜集中…' : '立即搜集到期源'}
          </button>
          <button
            type="button"
            className="button small"
            disabled={runningCollect}
            onClick={() => void runCollectNow(true)}
          >
            全量刷新全部源
          </button>
        </div>
      </div>
    </>
  );
}
