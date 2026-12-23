import { createContext, useContext, useRef, useState, type ReactNode } from 'react';
import { ApiError } from '../api/client';
import { ReleaseRequiredDialog } from '../components/ReleaseRequiredDialog';
import type { Task } from '../types';

export interface ReleaseGateTarget {
  taskId?: string;
  findTask?: () => Promise<Task>;
  draft?: Partial<Task>;
  assignBeforeRetry?: boolean;
}

type Run = <T>(target: ReleaseGateTarget, action: (releaseId?: string) => Promise<T>) => Promise<T | undefined>;

interface PendingAction {
  target: ReleaseGateTarget;
  cancel: () => void;
  resume: (releaseId: string) => void;
}

const ReleaseGateContext = createContext<Run>((_target, action) => action());

export function ReleaseGateProvider({ children }: { children: ReactNode }) {
  const [pending, setPending] = useState<PendingAction | null>(null);
  const active = useRef<PendingAction | null>(null);

  const run: Run = async (target, action) => {
    try {
      return await action();
    } catch (error) {
      if (!(error instanceof ApiError && error.status === 409 && error.code === 'release_required')) throw error;
      if (active.current) throw error;

      return new Promise((resolve, reject) => {
        const finish = () => {
          active.current = null;
          setPending(null);
        };
        const blocked = {
          target,
          cancel: () => {
            finish();
            resolve(undefined);
          },
          resume: (releaseId: string) => {
            finish();
            // The caller handles any error from the single replay, including another conflict.
            Promise.resolve().then(() => action(releaseId)).then(resolve, reject);
          },
        };
        active.current = blocked;
        setPending(blocked);
      });
    }
  };

  return (
    <ReleaseGateContext.Provider value={run}>
      {children}
      {pending && <ReleaseRequiredDialog target={pending.target} onCancel={pending.cancel} onContinue={pending.resume} />}
    </ReleaseGateContext.Provider>
  );
}

export function useReleaseGate() {
  return useContext(ReleaseGateContext);
}
