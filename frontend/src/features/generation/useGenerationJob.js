import { useEffect, useRef, useState } from "react";

import { rememberSchedules } from "../schedule-viewer/scheduleHistory.js";
import { generationApi } from "./api.js";
import { isFinal } from "./jobStatus.js";

export const POLL_INTERVAL_MS = 1900;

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
  if (current?.id !== next.id) {
    return next;
  }
  if (isFinal(current.status) && !isFinal(next.status)) {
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
  const requestVersion = useRef(0);
  const restorationRequest = useRef(null);
  const startPending = useRef(false);

  const start = async (options) => {
    if (startPending.current || restoring || (job && !isFinal(job.status))) return;
    startPending.current = true;
    requestVersion.current += 1;
    setStartError(null);
    setPollError(null);
    setCancelError(null);
    setCancelRequested(false);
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
      restorationRequest.current = { id, promise: generationApi.get(id) };
    }
    const request = restorationRequest.current;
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
    };
  }, [key]);

  const cancel = async () => {
    requestVersion.current += 1;
    setCancelError(null);
    setCancelling(true);
    try {
      const next = await generationApi.cancel(job.id);
      setJob((current) => preferLatestStatus(current, next));
      setCancelRequested(!isFinal(next.status));
    } catch (error) {
      setCancelError(error);
      if (error.code === "JOB_NOT_CANCELLABLE") {
        try {
          const next = await generationApi.get(job.id);
          setJob((current) => preferLatestStatus(current, next));
          setCancelRequested(false);
        } catch (refreshError) {
          setCancelError(refreshError);
        }
      }
    } finally {
      setCancelling(false);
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

    async function poll() {
      const startedAt = Date.now();
      const version = requestVersion.current;
      let keepPolling = true;

      try {
        const next = await generationApi.get(jobId);
        if (active && requestVersion.current === version) {
          setPollError(null);
          setJob((current) => preferLatestStatus(current, next));
          keepPolling = !isFinal(next.status);
        }
      } catch (error) {
        if (active && requestVersion.current === version) {
          if (error.code === "NOT_FOUND") {
            storeJobId(key, null);
            setJob(null);
            setPollError(error);
            keepPolling = false;
          } else {
            setPollError(error);
          }
        }
      } finally {
        if (active && keepPolling) {
          const elapsed = Date.now() - startedAt;
          timer = setTimeout(poll, Math.max(0, POLL_INTERVAL_MS - elapsed));
        }
      }
    }

    timer = setTimeout(poll, POLL_INTERVAL_MS);

    return () => {
      active = false;
      clearTimeout(timer);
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
