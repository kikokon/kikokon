import { confirmDialog } from 'primereact/confirmdialog';
import { api } from '../api/client';

export async function mergeWithWorktreeConfirmation(
  taskId: string,
  allowPendingCi: boolean,
  options?: Parameters<typeof api.mergeTaskPullRequest>[2],
) {
  let result = await api.mergeTaskPullRequest(taskId, allowPendingCi, options);
  while (result.worktree_confirmation) {
    const confirmed = await new Promise<boolean>((resolve) => {
      confirmDialog({
        header: 'Worktree vor dem Merge prüfen',
        message: `${result.message} Der Merge übernimmt nur den Stand des Pull-Requests. Der Worktree bleibt erhalten. Trotzdem mergen?`,
        icon: 'pi pi-exclamation-triangle',
        acceptClassName: 'p-button-warning',
        acceptLabel: 'Trotzdem mergen',
        rejectLabel: 'Abbrechen',
        onHide: (choice) => resolve(choice === 'accept'),
      });
    });
    if (!confirmed) return null;
    result = await api.mergeTaskPullRequest(taskId, allowPendingCi, {
      ...options,
      worktreeConfirmation: result.worktree_confirmation,
    });
  }
  return result;
}
