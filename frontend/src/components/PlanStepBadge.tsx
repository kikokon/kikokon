import type { Task } from '../types';

/** Schritt im Konzept-Umsetzungsplan (z. B. „#3 · A1“); nichts, wenn der Task nicht aus einem Konzept stammt. */
export function PlanStepBadge({ task, className = '' }: { task: Pick<Task, 'plan_step' | 'plan_key'>; className?: string }) {
  if ((task.plan_step === null || task.plan_step === undefined) && !task.plan_key) return null;
  const label = [typeof task.plan_step === 'number' ? `#${task.plan_step}` : '', task.plan_key || ''].filter(Boolean).join(' · ');
  return (
    <span
      className={`font-mono text-xs text-teal-800 bg-teal-50 border-1 border-teal-200 px-1 border-round flex-shrink-0 ${className}`}
      title="Schritt im Konzept-Umsetzungsplan (Abhängigkeiten zuerst)"
    >
      {label}
    </span>
  );
}
