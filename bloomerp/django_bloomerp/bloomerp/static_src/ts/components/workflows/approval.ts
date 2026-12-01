import htmx from 'htmx.org';
import { createModalInstance } from '../../utils/modals';
import { tabId } from '../../utils/tabId';

/** Open immediate workflow reviews in the document that initiated the run. */
export function initWorkflowApprovals(): void {
    document.addEventListener('bloomerp:notification-action', (event: Event): void => {
        const data = (event as CustomEvent).detail;
        if (data.action !== 'workflow.approval.requested' || !tabId || data.origin_tab_id !== tabId || !data.review_url) return;

        const modal = createModalInstance('bloomerp-general-use-modal', document.body);
        const body = modal.getBodyElement();
        if (!body) {
            modal.destroy();
            return;
        }
        modal.setTitle('Review workflow');
        modal.setSize('lg');
        void htmx.ajax('get', data.review_url, { target: body }).then(() => {
            if (body.querySelector('form')) modal.open();
            else modal.destroy();
        }).catch(() => modal.destroy());
    });
}
