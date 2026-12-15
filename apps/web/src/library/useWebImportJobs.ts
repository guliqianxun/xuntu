import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api } from '../app/api';
import { emitRssChanged } from './rss-types';
import type { WebImportJob } from './WebImportDialog';

export const ACK_JOBS_STORAGE_KEY = 'xuntu:acknowledged-web-jobs:v1';
export const JOB_AUTO_FADE_MS = 6000;

const ACTIVE_STATUSES = new Set(['queued', 'fetching', 'archiving_images', 'saving']);
const TERMINAL_STATUSES = new Set(['completed', 'failed', 'cancelled']);

function readAcknowledgedJobs(): Set<string> {
  try {
    const raw = window.localStorage.getItem(ACK_JOBS_STORAGE_KEY);
    if (!raw) return new Set();
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed)
      ? new Set(parsed.filter((item): item is string => typeof item === 'string'))
      : new Set();
  } catch {
    return new Set();
  }
}

function writeAcknowledgedJobs(ids: Set<string>) {
  try {
    window.localStorage.setItem(ACK_JOBS_STORAGE_KEY, JSON.stringify([...ids].slice(-64)));
  } catch {
    // Ignore storage quota / private mode errors.
  }
}

export function useWebImportJobs(onPapersChanged: () => void) {
  const [webJobs, setWebJobs] = useState<WebImportJob[]>([]);
  const [cancellingJobIds, setCancellingJobIds] = useState<Set<string>>(() => new Set());
  const [acknowledgedJobs, setAcknowledgedJobs] = useState<Set<string>>(readAcknowledgedJobs);
  const [fadingJobs, setFadingJobs] = useState<Set<string>>(() => new Set());
  const fadeTimersRef = useRef<Map<string, number[]>>(new Map());
  const seenCompletedJobsRef = useRef<Set<string>>(new Set());
  const seenTerminalJobsRef = useRef<Set<string>>(new Set());

  const refreshWebJobs = useCallback(() => {
    api<{ jobs: WebImportJob[] }>('/web/import-jobs')
      .then((res) => {
        setWebJobs(res.jobs);
        let newlyCompleted = false;
        let newlyTerminal = false;
        for (const job of res.jobs) {
          if (job.status === 'completed' && !seenCompletedJobsRef.current.has(job.job_id)) {
            seenCompletedJobsRef.current.add(job.job_id);
            newlyCompleted = true;
          }
          if (TERMINAL_STATUSES.has(job.status) && !seenTerminalJobsRef.current.has(job.job_id)) {
            seenTerminalJobsRef.current.add(job.job_id);
            newlyTerminal = true;
          }
        }
        if (newlyCompleted) onPapersChanged();
        if (newlyTerminal) emitRssChanged();
      })
      .catch(() => {
        // Ignore transient polling failures.
      });
  }, [onPapersChanged]);

  const acknowledgeJob = useCallback((jobId: string) => {
    const timers = fadeTimersRef.current.get(jobId);
    if (timers) {
      timers.forEach((id) => window.clearTimeout(id));
      fadeTimersRef.current.delete(jobId);
    }
    setAcknowledgedJobs((prev) => {
      if (prev.has(jobId)) return prev;
      const next = new Set(prev).add(jobId);
      writeAcknowledgedJobs(next);
      return next;
    });
    setFadingJobs((prev) => {
      if (!prev.has(jobId)) return prev;
      const next = new Set(prev);
      next.delete(jobId);
      return next;
    });
  }, []);

  const cancelWebJob = useCallback(
    async (jobId: string) => {
      setCancellingJobIds((prev) => new Set(prev).add(jobId));
      try {
        const updated = await api<WebImportJob>(
          `/web/import-jobs/${encodeURIComponent(jobId)}/cancel`,
          {
            method: 'POST',
          },
        );
        setWebJobs((prev) => prev.map((item) => (item.job_id === jobId ? updated : item)));
        emitRssChanged();
      } catch {
        refreshWebJobs();
      } finally {
        setCancellingJobIds((prev) => {
          const next = new Set(prev);
          next.delete(jobId);
          return next;
        });
      }
    },
    [refreshWebJobs],
  );

  const removeWebJob = useCallback(
    async (jobId: string) => {
      acknowledgeJob(jobId);
      try {
        await api(`/web/import-jobs/${encodeURIComponent(jobId)}`, { method: 'DELETE' });
        setWebJobs((prev) => prev.filter((item) => item.job_id !== jobId));
      } catch {
        refreshWebJobs();
      }
    },
    [acknowledgeJob, refreshWebJobs],
  );

  const clearFinishedWebJobs = useCallback(async () => {
    try {
      await api('/web/import-jobs', { method: 'DELETE' });
      setWebJobs((prev) => prev.filter((item) => ACTIVE_STATUSES.has(item.status)));
    } catch {
      refreshWebJobs();
    }
  }, [refreshWebJobs]);

  const prependWebJob = useCallback((job: WebImportJob) => {
    setWebJobs((prev) => [job, ...prev.filter((item) => item.job_id !== job.job_id)]);
  }, []);

  useEffect(refreshWebJobs, [refreshWebJobs]);

  const hasActiveWebJobs = webJobs.some((job) => ACTIVE_STATUSES.has(job.status));
  useEffect(() => {
    if (!hasActiveWebJobs) return;
    const timer = window.setInterval(refreshWebJobs, 1200);
    return () => window.clearInterval(timer);
  }, [hasActiveWebJobs, refreshWebJobs]);

  useEffect(() => {
    const now = Date.now();
    const timersMap = fadeTimersRef.current;
    for (const job of webJobs) {
      if (
        !TERMINAL_STATUSES.has(job.status) ||
        acknowledgedJobs.has(job.job_id) ||
        timersMap.has(job.job_id)
      ) {
        continue;
      }
      const finishedMs = (job.finished_at ?? job.updated_at) * 1000;
      const ageMs = Math.max(0, now - finishedMs);
      const remainingMs = JOB_AUTO_FADE_MS - ageMs;
      if (remainingMs <= 0) {
        acknowledgeJob(job.job_id);
        continue;
      }
      const fadeDelay = Math.max(0, remainingMs - 450);
      const t1 = window.setTimeout(() => {
        setFadingJobs((prev) => new Set(prev).add(job.job_id));
      }, fadeDelay);
      const t2 = window.setTimeout(() => {
        timersMap.delete(job.job_id);
        acknowledgeJob(job.job_id);
      }, remainingMs);
      timersMap.set(job.job_id, [t1, t2]);
    }
  }, [webJobs, acknowledgedJobs, acknowledgeJob]);

  useEffect(() => {
    const timersMap = fadeTimersRef.current;
    return () => {
      for (const ids of timersMap.values()) {
        ids.forEach((id) => window.clearTimeout(id));
      }
      timersMap.clear();
    };
  }, []);

  const visibleWebJobs = useMemo(() => {
    const now = Date.now();
    return webJobs.filter((job) => {
      if (ACTIVE_STATUSES.has(job.status)) return true;
      if (acknowledgedJobs.has(job.job_id)) return false;
      const finishedMs = (job.finished_at ?? job.updated_at) * 1000;
      return now - finishedMs < JOB_AUTO_FADE_MS;
    });
  }, [webJobs, acknowledgedJobs]);

  const runningWebJobCount = useMemo(
    () => webJobs.filter((job) => ACTIVE_STATUSES.has(job.status)).length,
    [webJobs],
  );

  return {
    webJobs,
    visibleWebJobs,
    fadingJobs,
    cancellingJobIds,
    runningWebJobCount,
    refreshWebJobs,
    cancelWebJob,
    acknowledgeJob,
    removeWebJob,
    clearFinishedWebJobs,
    prependWebJob,
  };
}
