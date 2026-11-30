import htmx from "htmx.org";

import { getComponent } from "../BaseComponent";
import { BaseWidget } from "./BaseWidget";
import FilterContainer from "../filters/FilterContainer";
import type { Filter, FilterCondition } from "../filters/definition";
import { t } from "@/utils/i18n";
import { Modal } from "../Modal";
import PermissionCheckboxes from "../inputs/PermissionCheckboxes";
import { clearInlineAlert, renderInlineAlert } from "../../utils/alerts";
import { getCsrfToken } from "../../utils/cookies";
import { fetchFromComponent } from "../../utils/requestContext";
import { addTooltip } from "../../utils/tooltip";

interface FieldData {
    id: string;
    name: string;
    label: string;
}

type RowPolicyConditionState = FilterCondition;

interface RowPolicyRuleState {
    rule: Filter;
    permissions: string[];
}

interface AccessRule {
    row_permissions: Array<Filter & { permissions: string[] }>;
    field_permissions: Record<string, string[]>;
}

interface PolicyContent {
    global_permissions: string[];
    access_rules: AccessRule[];
}

enum PermissionScope {
    GLOBAL = "global",
    ROW = "row",
    FIELD = "column",
}

/** Edit a policy document through the model form's row and field controls. */
export default class PolicyEditorWidget extends BaseWidget {
    private contentTypeId = "";
    private fieldBeingEdited: FieldData | null = null;
    private editingRowPolicyIndex: number | null = null;
    private editingAllObjects = false;
    private previewTarget: HTMLElement | null = null;
    private previewRequest: AbortController | null = null;

    private fieldLookup = new Map<string, FieldData>();

    private contentInput: HTMLInputElement | null = null;
    private ruleSelect: HTMLSelectElement | null = null;
    private removeRuleButton: HTMLButtonElement | null = null;
    private controls: AbortController | null = null;
    private activeRule = 0;
    private accessRules: AccessRule[] = [];
    private rowPolicyAlert: HTMLElement | null = null;
    private rowPolicyQuery: HTMLElement | null = null;
    private rowPolicyFilterTarget: HTMLElement | null = null;
    private fieldPolicyAlert: HTMLElement | null = null;
    private rowPolicyPreview: HTMLElement | null = null;
    private fieldPolicyPreview: HTMLElement | null = null;

    private addRowPolicyBtn: HTMLElement | null = null;
    private addFieldPolicyBtn: HTMLElement | null = null;

    private globalPermissionComp: PermissionCheckboxes | null = null;
    private rowPermissionComp: PermissionCheckboxes | null = null;
    private fieldPermissionComp: PermissionCheckboxes | null = null;
    private permissionLabelLookup = new Map<string, string>();

    private rowPolicyModal: Modal | null = null;
    private fieldPolicyModal: Modal | null = null;

    private rowPolicyRules: RowPolicyRuleState[] = [];
    private fieldPolicies: Record<string, string[]> = {};

    private readonly onAddRowPolicy = () => this.addRowPolicy();
    private readonly onAddFieldPolicy = () => this.addFieldPolicy();

    /** Initialize the rule controls and loaded permission document. */
    public initialize(): void {
        if (!this.element) {
            return;
        }

        this.contentTypeId = this.element.dataset.contentTypeId || "";

        this.initializeDomReferences();
        this.initializeFieldLookup();
        this.initializePermissionComponents();
        this.initializePermissionLabelLookup();
        this.initializeModals();
        this.restorePolicyContent();
        this.bindInteractiveElements();
        this.syncPolicyContent(false);
        void this.renderPermissionsPreview();
    }

    /** Dispose of the rule controls and portaled grant dialogs. */
    public destroy(): void {
        this.globalPermissionComp?.setOnChange(null);
        this.controls?.abort();
        this.previewRequest?.abort();
        for (const modal of [this.rowPolicyModal, this.fieldPolicyModal]) {
            const element = modal?.element;
            modal?.destroy();
            element?.remove();
        }
        super.destroy();
    }

    /** Clean up body-mounted controls when HTMX removes this editor. */
    private readonly onCleanup = (event: Event): void => {
        if (event.target === this.element) this.destroy();
    };

    /** Capture the editor and its dialogs before modal initialization moves them. */
    private initializeDomReferences(): void {
        if (!this.element) {
            return;
        }

        this.contentInput = this.element.closest('[bloomerp-component="policy-content-editor"]')
            ?.querySelector<HTMLInputElement>("[data-policy-content]") ?? null;
        this.ruleSelect = this.element.querySelector<HTMLSelectElement>("[data-policy-rule-select]");
        this.removeRuleButton = this.element.querySelector<HTMLButtonElement>("[data-policy-rule-remove]");
        this.rowPolicyAlert = this.getEditorElement("row-policy-alert");
        this.rowPolicyFilterTarget = this.getEditorElement("permissions-modal-filter-target");
        this.rowPolicyQuery = this.rowPolicyFilterTarget?.closest<HTMLElement>("[data-row-policy-query]") ?? null;
        this.fieldPolicyAlert = this.getEditorElement("field-policy-alert");
        this.rowPolicyPreview = this.element.querySelector<HTMLElement>("[data-row-policy-preview]");
        this.fieldPolicyPreview = this.element.querySelector<HTMLElement>("[data-field-policy-preview]");
        this.previewTarget = this.element.querySelector<HTMLElement>("#permissions-table-preview");

        this.addRowPolicyBtn = this.getEditorElement("add-row-policy-btn");
        this.addFieldPolicyBtn = this.getEditorElement("add-field-policy-btn");
    }

    /** Load the complete field catalog from the field permissions dropdown. */
    private initializeFieldLookup(): void {
        this.fieldLookup.clear();
        const catalog = this.element?.querySelector('[data-policy-field-picker="field"]');
        for (const field of catalog?.querySelectorAll<HTMLElement>("[data-policy-field]") ?? []) {
            const id = field.dataset.fieldId;
            if (!id) continue;
            this.fieldLookup.set(id, {
                id,
                name: field.dataset.fieldName ?? "",
                label: field.textContent?.trim() || id,
            });
        }
    }

    private initializePermissionComponents(): void {
        this.globalPermissionComp = this.getPermissionCheckboxComponent(`global-permissions-${this.contentTypeId}`);
        this.rowPermissionComp = this.getPermissionCheckboxComponent(`row-policy-permissions-${this.contentTypeId}`);
        this.fieldPermissionComp = this.getPermissionCheckboxComponent(`field-policy-permissions-${this.contentTypeId}`);
    }

    private initializeModals(): void {
        this.rowPolicyModal = this.getModalComponent("row-policy-modal");
        this.fieldPolicyModal = this.getModalComponent("field-policy-modal");
    }

    private initializePermissionLabelLookup(): void {
        this.permissionLabelLookup.clear();

        if (!this.element) {
            return;
        }

        this.element.querySelectorAll<HTMLLabelElement>("label").forEach((label) => {
            const input = label.querySelector<HTMLInputElement>("input[type='checkbox']");
            const text = label.querySelector<HTMLElement>("span")?.textContent?.trim() || "";

            if (!input?.value || !text || input.value === "__all__") {
                return;
            }

            this.permissionLabelLookup.set(input.value, text);
        });
    }

    /** Bind searchable field menus, permission changes and rule controls. */
    private bindInteractiveElements(): void {
        this.controls = new AbortController();
        const options = { signal: this.controls.signal };
        this.element?.addEventListener("htmx:beforeCleanupElement", this.onCleanup, options);
        this.addRowPolicyBtn?.addEventListener("click", this.onAddRowPolicy, options);
        this.addFieldPolicyBtn?.addEventListener("click", this.onAddFieldPolicy, options);
        this.ruleSelect?.addEventListener("change", () => this.selectRule(), options);
        this.element?.querySelector("[data-policy-rule-add]")?.addEventListener("click", () => this.addRule(), options);
        this.removeRuleButton?.addEventListener("click", () => this.removeRule(), options);
        this.globalPermissionComp?.setOnChange(this.globalPermissionsChanged.bind(this));

        for (const picker of this.element?.querySelectorAll<HTMLElement>("[data-policy-field-picker]") ?? []) {
            this.bindFieldPicker(picker, options);
        }
    }

    /** Bind search and selection inside a Cotton dropdown. */
    private bindFieldPicker(picker: HTMLElement, options: AddEventListenerOptions): void {
        const search = picker.querySelector<HTMLInputElement>("[data-policy-field-search]");
        if (!search) return;
        search.addEventListener("input", this.filterFieldChoices.bind(this, picker, search), options);
        search.addEventListener("keydown", this.selectFirstFieldChoice.bind(this, picker), options);
        picker.addEventListener("click", this.selectFieldChoice.bind(this, picker), options);
        picker.addEventListener("dropdown-dismissed", this.resetFieldSearch.bind(this, picker, search), options);
    }

    /** Filter the dropdown by the visible label or model field name. */
    private filterFieldChoices(picker: HTMLElement, search: HTMLInputElement): void {
        const query = search.value.trim().toLocaleLowerCase();
        let hasMatches = false;
        for (const choice of picker.querySelectorAll<HTMLElement>("[data-policy-field]")) {
            const label = choice.textContent?.trim().toLocaleLowerCase() ?? "";
            const name = choice.dataset.fieldName?.toLocaleLowerCase() ?? "";
            choice.hidden = !label.includes(query) && !name.includes(query);
            hasMatches ||= !choice.hidden;
        }
        const empty = picker.querySelector<HTMLElement>("[data-policy-field-empty]");
        if (empty) empty.hidden = hasMatches;
    }

    /** Clear the search when the dropdown closes. */
    private resetFieldSearch(picker: HTMLElement, search: HTMLInputElement): void {
        search.value = "";
        this.filterFieldChoices(picker, search);
    }

    /** Select the first visible field on Enter without submitting the policy form. */
    private selectFirstFieldChoice(picker: HTMLElement, event: KeyboardEvent): void {
        if (event.key !== "Enter" || event.isComposing) return;
        event.preventDefault();
        picker.querySelector<HTMLButtonElement>('[data-policy-field]:not([hidden]) [role="menuitem"]')?.click();
    }

    /** Open the grant dialog for the clicked dropdown item. */
    private selectFieldChoice(picker: HTMLElement, event: MouseEvent): void {
        const target = event.target;
        if (!(target instanceof Element)) return;
        const choice = target.closest('[role="menuitem"]')?.closest<HTMLElement>("[data-policy-field]");
        const field = this.fieldLookup.get(choice?.dataset.fieldId ?? "");
        if (!field) return;
        if (picker.dataset.policyFieldPicker === "row") {
            void this.openRowPolicyModal(field);
        } else {
            this.openFieldPolicyModal(field);
        }
    }

    /** Find a control whether its dialog has been moved to the modal portal. */
    private getEditorElement(id: string): HTMLElement | null {
        return this.element?.querySelector<HTMLElement>(`#${id}`)
            ?? this.element?.ownerDocument.getElementById(id)
            ?? null;
    }

    /** Resolve a permission control within this rule editor. */
    private getPermissionCheckboxComponent(id: string): PermissionCheckboxes | null {
        const element = this.getEditorElement(id);
        return element ? (getComponent(element) as PermissionCheckboxes | null) : null;
    }

    /** Initialize a rule dialog and retain its component after it moves into the portal. */
    private getModalComponent(id: string): Modal | null {
        const element = this.getEditorElement(id);
        return element ? (getComponent(element) as Modal | null) : null;
    }

    /** Read checked permissions within the currently allowed scope. */
    private getPermissionValues(scope: PermissionScope): string[] {
        const component = this.getPermissionComponent(scope);
        const values = component?.getValues() ?? [];
        if (scope === PermissionScope.GLOBAL) return values;
        const globallyAllowed = new Set(this.getSelectedGlobalPermissions());
        return values.filter(permission => globallyAllowed.has(permission));
    }

    private getPermissionComponent(scope: PermissionScope): PermissionCheckboxes | null {
        switch (scope) {
            case PermissionScope.GLOBAL:
                return this.globalPermissionComp;
            case PermissionScope.ROW:
                return this.rowPermissionComp;
            case PermissionScope.FIELD:
                return this.fieldPermissionComp;
            default:
                return null;
        }
    }

    /** Resolve the grouped filter editor nested in the row dialog. */
    private getRowPolicyEditor(): FilterContainer {
        const root = this.rowPolicyFilterTarget?.querySelector<HTMLElement>("[bloomerp-component='unified-filter-container']");
        const editor = root ? getComponent(root) as FilterContainer | null : null;
        if (!editor) throw new Error(t("The filter editor is not ready."));
        return editor;
    }

    /** Prepare permission choices and show the query only for conditional rules. */
    private async openRowPolicyModal(field: FieldData, index: number | null = null): Promise<void> {
        const existing = index === null ? undefined : this.rowPolicyRules[index];
        this.editingRowPolicyIndex = index;
        this.editingAllObjects = existing
            ? existing.rule.connector === "AND" && existing.rule.conditions.length === 0
            : field.id === "__all__";
        if (this.rowPolicyQuery) this.rowPolicyQuery.hidden = this.editingAllObjects;
        clearInlineAlert(this.rowPolicyAlert);
        this.rowPolicyModal?.open();
        try {
            this.setModalPermissions(PermissionScope.ROW, existing?.permissions ?? []);
            if (!this.editingAllObjects) {
                const rule: Filter = existing?.rule ?? {
                    connector: "AND",
                    conditions: [{ field_path: field.name, lookup_id: "", value: null }],
                };
                this.getRowPolicyEditor().setFilters([rule]);
            }
        } catch (error) {
            renderInlineAlert(this.rowPolicyAlert, (error as Error).message, t("Invalid row policy"));
        }
    }

    /** Show the grants configured on the selected field. */
    private openFieldPolicyModal(field: FieldData): void {
        this.fieldBeingEdited = field;
        clearInlineAlert(this.fieldPolicyAlert);
        this.setModalPermissions(PermissionScope.FIELD, this.getExistingFieldPolicyValues(field.id));
        this.fieldPolicyModal?.open();
    }

    /** Save the row predicate and its selected permissions into the active rule. */
    private addRowPolicy(): void {
        const permissions = this.getPermissionValues(PermissionScope.ROW);
        if (permissions.length === 0) {
            renderInlineAlert(this.rowPolicyAlert, t("Please select at least one permission for the row policy."), t("Permission required"));
            return;
        }
        try {
            const groups: Filter[] = this.editingAllObjects
                ? [{ connector: "AND", conditions: [] }]
                : this.getRowPolicyEditor().getFilters();
            if (groups.length !== 1) throw new Error(t("A row policy rule requires exactly one condition group."));
            const nextRule: RowPolicyRuleState = { permissions, rule: groups[0] };
            if (this.editingRowPolicyIndex !== null) this.rowPolicyRules.splice(this.editingRowPolicyIndex, 1, nextRule);
            else this.rowPolicyRules.push(nextRule);
            this.editingRowPolicyIndex = null;
            clearInlineAlert(this.rowPolicyAlert);
            this.rowPermissionComp?.reset();
            this.rowPolicyModal?.close();
            this.renderRowPolicyPreview();
            this.syncPolicyContent();
            void this.renderPermissionsPreview();
        } catch (error) {
            renderInlineAlert(this.rowPolicyAlert, (error as Error).message, t("Invalid row policy"));
        }
    }

    /** Save the chosen field permissions into the active rule. */
    private addFieldPolicy(): void {
        const permissions = this.getPermissionValues(PermissionScope.FIELD);
        if (permissions.length === 0) {
            renderInlineAlert(this.fieldPolicyAlert, "Please select at least one permission for the field policy.", "Permission required");
            return;
        }

        if (!this.fieldBeingEdited) {
            renderInlineAlert(this.fieldPolicyAlert, "Please choose a field before adding a field policy.", "Field required");
            return;
        }

        clearInlineAlert(this.fieldPolicyAlert);

        this.applyFieldPolicyPermissions(this.fieldBeingEdited.id, permissions);
        this.fieldPermissionComp?.reset();
        this.fieldPolicyModal?.close();
        this.renderFieldPolicyPreview();
        this.syncPolicyContent();
        void this.renderPermissionsPreview();
    }

    /** Render the row and field grants in the active rule. */
    private renderPreviews(): void {
        this.renderRowPolicyPreview();
        this.renderFieldPolicyPreview();
    }

    private formatRowPolicyRuleLabel(rowPolicyRule: RowPolicyRuleState): string {
        const { connector, conditions } = rowPolicyRule.rule;
        if (!conditions.length) return connector === "AND" ? t("All objects") : t("No objects");
        return conditions.map(condition =>
            `${condition.field_path} ${condition.lookup_id} ${typeof condition.value === "string" ? condition.value : JSON.stringify(condition.value)}`
        ).join(` ${connector} `);
    }

    private formatRowPolicyRuleTooltip(rowPolicyRule: RowPolicyRuleState): string {
        return this.formatRowPolicyRuleLabel(rowPolicyRule);
    }

    private fieldForCondition(condition?: RowPolicyConditionState): FieldData | undefined {
        if (!condition) return this.fieldLookup.get("__all__");
        return [...this.fieldLookup.values()].find(field => field.name === condition.field_path.split("__")[0]);
    }

    /** Render editable badges for the active rule’s row predicates. */
    private renderRowPolicyPreview(): void {
        if (!this.rowPolicyPreview) {
            return;
        }

        this.rowPolicyPreview.innerHTML = "";

        this.rowPolicyRules.forEach((rowPolicyRule, index) => {
            const badge = document.createElement("span");
            badge.className = "badge badge-primary max-w-full cursor-pointer";
            badge.dataset.rowPolicyIndex = String(index);
            badge.title = this.formatRowPolicyRuleTooltip(rowPolicyRule);

            const removeButton = document.createElement("button");
            removeButton.type = "button";
            removeButton.className = "badge-remove";
            removeButton.setAttribute("aria-label", "Remove row policy");
            removeButton.innerHTML = '<i class="fa fa-x"></i>';
            removeButton.addEventListener("click", (event) => {
                event.stopPropagation();
                this.rowPolicyRules.splice(index, 1);
                this.renderRowPolicyPreview();
                this.renderFieldPolicyPreview();
                this.syncPolicyContent();
                void this.renderPermissionsPreview();
            });

            const text = document.createElement("span");
            text.className = "min-w-0 truncate";
            text.textContent = this.formatRowPolicyRuleLabel(rowPolicyRule);

            badge.appendChild(removeButton);
            badge.appendChild(text);
            badge.addEventListener("click", () => {
                const field = this.fieldForCondition(rowPolicyRule.rule.conditions[0]) ?? {
                    id: "", name: "", label: "",
                };
                void this.openRowPolicyModal(field, index);
            });

            this.rowPolicyPreview?.appendChild(badge);
        });

    }

    /** Render editable badges for the active rule’s field permissions. */
    private renderFieldPolicyPreview(): void {
        if (!this.fieldPolicyPreview) {
            return;
        }

        this.fieldPolicyPreview.innerHTML = "";

        Object.keys(this.fieldPolicies).forEach((fieldId) => {
            const field = this.fieldLookup.get(fieldId);
            if (!field) {
                return;
            }

            const badge = document.createElement("span");
            badge.className = "badge badge-primary max-w-full cursor-pointer";
            badge.dataset.fieldId = fieldId;

            const removeButton = document.createElement("button");
            removeButton.type = "button";
            removeButton.className = "badge-remove";
            removeButton.setAttribute("aria-label", "Remove field policy");
            removeButton.innerHTML = '<i class="fa fa-x"></i>';
            removeButton.addEventListener("click", (event) => {
                event.stopPropagation();
                delete this.fieldPolicies[fieldId];
                this.renderFieldPolicyPreview();
                this.syncPolicyContent();
                void this.renderPermissionsPreview();
            });

            const text = document.createElement("span");
            text.className = "min-w-0 truncate";
            text.textContent = field.label;

            badge.appendChild(removeButton);
            badge.appendChild(text);
            addTooltip(badge, {
                text: this.getPermissionTooltipTitle(this.fieldPolicies[fieldId]),
                position: "top",
            });
            badge.addEventListener("click", () => {
                this.openFieldPolicyModal(field);
            });
            this.fieldPolicyPreview?.appendChild(badge);
        });

    }

    /** Read the policy document submitted by the model form. */
    public getValue(): PolicyContent {
        let content: Partial<PolicyContent> = {};
        try {
            content = JSON.parse(this.contentInput?.value || "{}") ?? {};
        } catch {
            // The bound form displays validation errors for invalid JSON.
        }
        return {
            global_permissions: Array.isArray(content.global_permissions) ? content.global_permissions : [],
            access_rules: Array.isArray(content.access_rules) ? content.access_rules : [],
        };
    }

    /** Replace the policy document and refresh the editor's visible controls. */
    public setValue(value: unknown, emitChange: boolean = false): void {
        if (!this.contentInput) return;
        this.contentInput.value = typeof value === "string" ? value : JSON.stringify(value ?? {});
        this.restorePolicyContent();
        this.syncPolicyContent(false);
        if (emitChange) this.emitValueChange();
        void this.renderPermissionsPreview();
    }

    /** Restore the rule groups and selected global permissions from the form value. */
    private restorePolicyContent(): void {
        const content = this.getValue();
        this.globalPermissionComp?.setValues(content.global_permissions);
        this.accessRules = content.access_rules;
        this.showRule(0);
    }

    /** Display one access rule and reset the controls that edit its grants. */
    private showRule(index: number): void {
        this.activeRule = index;
        this.editingRowPolicyIndex = null;
        const rule = this.accessRules[index];
        this.rowPolicyRules = (rule?.row_permissions ?? []).map(({ permissions, ...filter }) => ({
            permissions, rule: filter,
        }));
        this.fieldPolicies = {};
        for (const [key, permissions] of Object.entries(rule?.field_permissions ?? {})) {
            const field = this.fieldLookup.get(key) ?? [...this.fieldLookup.values()].find(item => item.name === key);
            if (field) this.fieldPolicies[field.id] = permissions;
        }
        this.refreshRuleControls();
        this.renderPreviews();
    }

    /** Refresh the rule selector after adding, removing or selecting a rule. */
    private refreshRuleControls(): void {
        if (!this.ruleSelect) return;
        const count = Math.max(1, this.accessRules.length);
        this.ruleSelect.replaceChildren();
        for (let index = 0; index < count; index++) {
            this.ruleSelect.add(new Option(`${t("Access rule")} ${index + 1}`, String(index)));
        }
        this.ruleSelect.value = String(this.activeRule);
        if (this.removeRuleButton) this.removeRuleButton.disabled = count === 1;
    }

    /** Persist the active rule before opening another rule's editor. */
    private selectRule(): void {
        this.syncPolicyContent();
        this.showRule(Number(this.ruleSelect?.value ?? 0));
    }

    /** Open an empty rule alongside the currently edited rules. */
    private addRule(): void {
        this.syncPolicyContent();
        this.accessRules.push({ row_permissions: [], field_permissions: {} });
        this.showRule(this.accessRules.length - 1);
    }

    /** Remove the active rule from the document and open its neighbor. */
    private removeRule(): void {
        if (this.accessRules.length <= 1) return;
        this.accessRules.splice(this.activeRule, 1);
        this.showRule(Math.min(this.activeRule, this.accessRules.length - 1));
        this.syncPolicyContent();
        void this.renderPermissionsPreview();
    }

    /** Remove rule grants for any global permission that has been deselected. */
    private globalPermissionsChanged(): void {
        this.captureActiveRule();
        const allowed = new Set(this.getSelectedGlobalPermissions());
        for (const rule of this.accessRules) {
            rule.row_permissions = rule.row_permissions
                .map(row => ({ ...row, permissions: row.permissions.filter(permission => allowed.has(permission)) }))
                .filter(row => row.permissions.length > 0);
            for (const [field, permissions] of Object.entries(rule.field_permissions)) {
                const filtered = permissions.filter(permission => allowed.has(permission));
                if (filtered.length) rule.field_permissions[field] = filtered;
                else delete rule.field_permissions[field];
            }
        }
        this.showRule(this.activeRule);
        this.syncPolicyContent();
        void this.renderPermissionsPreview();
    }

    /** Show globally selected choices from the dialog's permission scope. */
    private setModalPermissions(scope: PermissionScope, values: string[]): void {
        const component = this.getPermissionComponent(scope);
        if (!component?.element) return;
        const allowed = new Set(this.getSelectedGlobalPermissions());
        const options = Array.from(component.element.querySelectorAll<HTMLInputElement>('input[type="checkbox"]'));
        const availableCount = options.filter(input => input.value !== "__all__" && allowed.has(input.value)).length;
        for (const input of options) {
            const visible = input.value === "__all__" ? availableCount > 1 : allowed.has(input.value);
            const label = input.closest("label");
            if (label) label.hidden = !visible;
            input.disabled = !visible;
        }
        component.setValues(values.filter(value => allowed.has(value)));
    }

    /** Copy the visible rule controls into the policy's rule list. */
    private captureActiveRule(): void {
        this.accessRules[this.activeRule] = {
            row_permissions: this.rowPolicyRules.map(({ rule, permissions }) => ({ ...rule, permissions })),
            field_permissions: this.fieldPolicies,
        };
    }

    /** Serialize all edited rule groups as a single regular form value. */
    private syncPolicyContent(notify: boolean = true): void {
        if (!this.contentInput) return;
        this.captureActiveRule();
        const content: PolicyContent = {
            global_permissions: this.getSelectedGlobalPermissions(),
            access_rules: this.accessRules.filter(rule =>
                rule.row_permissions.length > 0 || Object.keys(rule.field_permissions).length > 0
            ),
        };
        const value = JSON.stringify(content);
        if (this.contentInput.value !== value) {
            this.contentInput.value = value;
            if (notify) this.emitValueChange();
        }
    }

    /** Notify the model form and other listeners about an updated policy document. */
    private emitValueChange(): void {
        this.contentInput?.dispatchEvent(new Event("input", { bubbles: true }));
        this.onChange();
    }

    /** Return the permissions explicitly granted to this field or wildcard. */
    private getExistingFieldPolicyValues(fieldId: string): string[] {
        return this.fieldPolicies[fieldId] ?? [];
    }

    private getPermissionDisplayLabel(permissionValue: string): string {
        return this.permissionLabelLookup.get(permissionValue) || permissionValue;
    }

    private getPermissionTooltipTitle(permissions: string[]): string {
        const labels = permissions.map((permission) => this.getPermissionDisplayLabel(permission));
        return labels.join(", ");
    }

    /** Store explicit and all-field grants independently for additive evaluation. */
    private applyFieldPolicyPermissions(fieldId: string, permissions: string[]): void {
        this.fieldPolicies[fieldId] = [...permissions];
    }

    /** Refresh the combined preview from the same draft submitted by the form. */
    private async renderPermissionsPreview(page = 1): Promise<void> {
        const target = this.previewTarget;
        if (!target) return;

        this.previewRequest?.abort();
        const pending = new AbortController();
        this.previewRequest = pending;
        target.innerHTML = `
            <div class="min-h-[60px] text-xs text-gray-400 flex items-center justify-center">
                Loading preview...
            </div>
        `;

        try {
            const csrfToken = getCsrfToken();
            const response = await fetchFromComponent(this.element, `/components/access-control/preview-permissions-table/${this.contentTypeId}/`, {
                method: "POST",
                signal: pending.signal,
                headers: {
                    ...(csrfToken ? { "X-CSRFToken": csrfToken } : {}),
                },
                body: new URLSearchParams({
                    page: String(page),
                    policy_content_json: JSON.stringify(this.getValue()),
                }),
            });
            if (!response.ok) throw new Error(t("Unable to load preview."));
            const html = await response.text();
            if (pending.signal.aborted) return;
            target.innerHTML = html;
            htmx.process(target);
            this.bindPreviewPagination();
        } catch {
            if (pending.signal.aborted) return;
            target.innerHTML = `
                <div class="rounded-xl border border-dashed border-red-200 bg-red-50 px-4 py-6 text-sm text-red-600">
                    Unable to load preview.
                </div>
            `;
        } finally {
            if (this.previewRequest === pending) this.previewRequest = null;
        }
    }

    /** Connect the page controls rendered for the latest policy draft. */
    private bindPreviewPagination(): void {
        if (!this.previewTarget) {
            return;
        }

        const buttons = this.previewTarget.querySelectorAll<HTMLElement>("[data-preview-page]");
        buttons.forEach((button) => {
            button.addEventListener("click", () => {
                const page = parseInt(button.dataset.previewPage || "1", 10);
                void this.renderPermissionsPreview(page);
            });
        });
    }

    /** Read the widget's currently selected model-level grants. */
    private getSelectedGlobalPermissions(): string[] {
        return this.getPermissionValues(PermissionScope.GLOBAL);
    }
}
