import BaseComponent from "../BaseComponent";

/** Keep individual permission checkboxes and their select-all control in sync. */
export default class PermissionCheckboxes extends BaseComponent {
    private allCheckbox: HTMLInputElement | undefined;
    private individualCheckboxes: HTMLInputElement[] = [];
    private onchangeCallback: (() => void) | null = null;

    /** Track changes even when the group contains a single permission. */
    public initialize(): void {
        if (!this.element) return;
        const name = this.element.dataset.name;
        const checkboxes = Array.from(this.element.querySelectorAll<HTMLInputElement>('input[type="checkbox"]'))
            .filter(checkbox => checkbox.name === name);
        this.allCheckbox = checkboxes.find(checkbox => checkbox.value === "__all__");
        this.individualCheckboxes = checkboxes.filter(checkbox => checkbox !== this.allCheckbox);
        this.element.addEventListener("change", this.handleChange);
        this.updateAllCheckbox();
    }

    /** Release the group listener and its change callback. */
    public destroy(): void {
        this.element?.removeEventListener("change", this.handleChange);
        this.onchangeCallback = null;
        this.allCheckbox = undefined;
        this.individualCheckboxes = [];
        super.destroy();
    }

    /** Apply select-all to available permissions and report the final selection. */
    private readonly handleChange = (event: Event): void => {
        const checkbox = event.target;
        if (checkbox === this.allCheckbox && this.allCheckbox) {
            const checked = this.allCheckbox.checked;
            for (const option of this.individualCheckboxes) {
                if (!option.disabled) option.checked = checked;
            }
        } else if (!(checkbox instanceof HTMLInputElement) || !this.individualCheckboxes.includes(checkbox)) {
            return;
        }
        this.updateAllCheckbox();
        this.onchangeCallback?.();
    };

    /** Reflect empty, partial and complete selections in the select-all checkbox. */
    private updateAllCheckbox(): void {
        if (!this.allCheckbox) return;
        const enabled = this.individualCheckboxes.filter(checkbox => !checkbox.disabled);
        const checkedCount = enabled.filter(checkbox => checkbox.checked).length;
        this.allCheckbox.checked = enabled.length > 0 && checkedCount === enabled.length;
        this.allCheckbox.indeterminate = checkedCount > 0 && !this.allCheckbox.checked;
    }

    /** Return the checked permission codenames without the select-all control. */
    public getValues(): string[] {
        return this.individualCheckboxes.filter(checkbox => checkbox.checked).map(checkbox => checkbox.value);
    }

    /** Clear all selected permissions. */
    public reset(): void {
        this.setValues([]);
    }

    /** Restore the selected permission codenames and refresh select-all. */
    public setValues(values: string[]): void {
        const selected = new Set(values);
        for (const checkbox of this.individualCheckboxes) {
            checkbox.checked = selected.has(checkbox.value);
        }
        this.updateAllCheckbox();
    }

    /** Set or clear the callback for user selection changes. */
    public setOnChange(callback: (() => void) | null): void {
        this.onchangeCallback = callback;
    }
}
