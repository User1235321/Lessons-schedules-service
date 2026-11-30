import { useEffect, useRef, useState } from "react";

import { ApiError } from "../../api/client.js";
import { rememberSchedules } from "../schedule-viewer/scheduleHistory.js";
import { generationApi } from "./api.js";
import { isFinal } from "./jobStatus.js";

export const POLL_INTERVAL_MS = 600;
export const POLL_REQUEST_TIMEOUT_MS = 1300;

async function getJobWithDeadline(jobId, controller = new AbortController()) {
  const { signal } = controller;
  let onAbort;
  const interrupted = new Promise((_, reject) => {
    onAbort = () => reject(new ApiError({
      status: 0,
      code: "POLL_TIMEOUT",
      message: "Истекло время ожидания состояния расчёта"
    }));
    signal.addEventListener("abort", onAbort, { once: true });
  });
  const timer = setTimeout(() => controller.abort(), POLL_REQUEST_TIMEOUT_MS);

  try {
    return await Promise.race([generationApi.get(jobId, { signal }), interrupted]);
  } finally {
    clearTimeout(timer);
    signal.removeEventListener("abort", onAbort);
  }
}

const generationStorageKey = (projectId) => `generation-job:${projectId}`;

function readStoredJobId(key) {
  try {
    return sessionStorage.getItem(key);
  } catch {
    return null;
  }
}

function storeJobId(key, jobId) {
  try {
    if (jobId === null) {
      sessionStorage.removeItem(key);
    } else {
      sessionStorage.setItem(key, jobId);
    }
  } catch {
    return;
  }
}

function preferLatestStatus(current, next) {
  if (current?.id !== next.id || isFinal(current.status)) {
    return current;
  }
  if (current.status === "RUNNING" && next.status === "QUEUED") {
    return current;
  }
  return next;
}

export function useGenerationJob(projectId, userId, {
  key = generationStorageKey(projectId), startJob = (options) => generationApi.start(projectId, options)
} = {}) {
  const [job, setJob] = useState(null);
  const [restoring, setRestoring] = useState(() => readStoredJobId(key) !== null);
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState(null);
  const [pollError, setPollError] = useState(null);
  const [cancelling, setCancelling] = useState(false);
  const [cancelRequested, setCancelRequested] = useState(false);
  const [cancelError, setCancelError] = useState(null);
  const [schedules, setSchedules] = useState(null);
  const [resultsLoading, setResultsLoading] = useState(false);
  const [resultsError, setResultsError] = useState(null);
  const [resultsAttempt, setResultsAttempt] = useState(0);
  const jobVersion = useRef(0);
  const statusSequence = useRef(0);
  const appliedSequence = useRef(0);
  const pollControl = useRef(null);
  const restorationRequest = useRef(null);
  const startPending = useRef(false);

  const start = async (options) => {
    if (startPending.current || restoring || (job && !isFinal(job.status))) return;
    startPending.current = true;
    jobVersion.current += 1;
    setStartError(null);
    setPollError(null);
    setCancelError(null);
    setCancelRequested(false);
    setCancelling(false);
    setStarting(true);
    try {
      const { job_id: id, status } = await startJob(options);
      storeJobId(key, id);
      setSchedules(null);
      setResultsError(null);
      setJob({ id, status, progress: null, error_message: null });
    } catch (error) {
      setStartError(error);
    } finally {
      startPending.current = false;
      setStarting(false);
    }
  };

  useEffect(() => {
    const id = readStoredJobId(key);
    if (id === null) {
      return undefined;
    }

    let stopped = false;
    if (restorationRequest.current?.id !== id) {
      const controller = new AbortController();
      restorationRequest.current = { id, controller, subscribers: 0, promise: getJobWithDeadline(id, controller) };
    }
    const request = restorationRequest.current;
    request.subscribers += 1;
    request.promise
      .then((restored) => {
        if (!stopped) {
          setJob(restored);
        }
      })
      .catch((error) => {
        if (stopped) {
          return;
        }
        if (error.code === "NOT_FOUND") {
          storeJobId(key, null);
        } else {
          setJob({ id, status: "UNKNOWN", progress: null, error_message: null });
          setPollError(error);
        }
      })
      .finally(() => {
        if (restorationRequest.current === request) {
          restorationRequest.current = null;
        }
        if (!stopped) {
          setRestoring(false);
        }
      });

    return () => {
      stopped = true;
      request.subscribers -= 1;
      queueMicrotask(() => {
        if (request.subscribers === 0) request.controller.abort();
      });
    };
  }, [key]);

  const cancel = async () => {
    const version = jobVersion.current;
    const sequence = ++statusSequence.current;
    const jobId = job.id;
    let refresh = false;
    setCancelError(null);
    setCancelling(true);
    try {
      const next = await generationApi.cancel(jobId);
      if (jobVersion.current !== version || next.id !== jobId) return;

      if (isFinal(next.status)) {
        pollControl.current?.stop();
      }
      if (isFinal(next.status) || sequence > appliedSequence.current) {
        appliedSequence.current = Math.max(appliedSequence.current, sequence);
        setJob((current) => preferLatestStatus(current, next));
      }
      setCancelRequested(!isFinal(next.status));
    } catch (error) {
      if (jobVersion.current !== version) return;
      setCancelError(error);
      if (error.code === "JOB_NOT_CANCELLABLE") {
        setCancelRequested(false);
        refresh = true;
      }
    } finally {
      if (jobVersion.current === version) {
        setCancelling(false);
        if (refresh) pollControl.current?.refresh();
      }
    }
  };

  const shouldPoll = job !== null && !isFinal(job.status);

  useEffect(() => {
    if (!shouldPoll) {
      return undefined;
    }

    const jobId = job.id;
    let active = true;
    let timer;
    let controller = null;
    let refreshRequested = false;

    function stop() {
      active = false;
      clearTimeout(timer);
      controller?.abort();
    }

    function refresh() {
      if (!active) return;
      clearTimeout(timer);
      if (controller) {
        refreshRequested = true;
      } else {
        void poll();
      }
    }

    async function poll() {
      if (!active || controller) return;
      const startedAt = Date.now();
      const version = jobVersion.current;
      const sequence = ++statusSequence.current;
      controller = new AbortController();
      let keepPolling = true;

      try {
        const next = await getJobWithDeadline(jobId, controller);
        if (active && jobVersion.current === version && next.id === jobId) {
          setPollError(null);
          if (isFinal(next.status)) {
            jobVersion.current += 1;
            setCancelling(false);
            setCancelRequested(false);
            keepPolling = false;
          }
          if (!keepPolling || sequence > appliedSequence.current) {
            appliedSequence.current = Math.max(appliedSequence.current, sequence);
            setJob((current) => preferLatestStatus(current, next));
          }
        }
      } catch (error) {
        if (active && jobVersion.current === version) {
          if (error.code === "NOT_FOUND") {
            jobVersion.current += 1;
            setCancelling(false);
            setCancelRequested(false);
            storeJobId(key, null);
            setJob(null);
            setPollError(error);
            keepPolling = false;
          } else {
            setPollError(error);
          }
        }
      } finally {
        controller = null;
        if (active && keepPolling) {
          const elapsed = Date.now() - startedAt;
          const delay = refreshRequested ? 0 : Math.max(0, POLL_INTERVAL_MS - elapsed);
          refreshRequested = false;
          timer = setTimeout(poll, delay);
        } else {
          stop();
        }
      }
    }

    pollControl.current = { stop, refresh };
    timer = setTimeout(poll, POLL_INTERVAL_MS);

    return () => {
      stop();
      pollControl.current = null;
    };
  }, [key, job?.id, shouldPoll]);

  useEffect(() => {
    if (job?.status !== "COMPLETED") {
      return undefined;
    }

    let active = true;
    setSchedules(null);
    setResultsError(null);
    setResultsLoading(true);

    generationApi
      .schedules(job.id)
      .then((next) => {
        if (active) {
          rememberSchedules(userId, projectId, next);
          setSchedules(next);
        }
      })
      .catch((error) => {
        if (active) {
          setResultsError(error);
        }
      })
      .finally(() => {
        if (active) {
          setResultsLoading(false);
        }
      });

    return () => {
      active = false;
    };
  }, [job?.id, job?.status, resultsAttempt, userId, projectId]);

  return {
    job,
    restoring,
    starting,
    startError,
    pollError,
    cancelling,
    cancelRequested,
    cancelError,
    schedules,
    resultsLoading,
    resultsError,
    start,
    cancel,
    retryResults: () => setResultsAttempt((attempt) => attempt + 1)
  };
}
