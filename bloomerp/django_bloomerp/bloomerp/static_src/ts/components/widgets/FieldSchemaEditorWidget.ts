import { BaseWidget } from './BaseWidget';

type Settings = Record<string, unknown>;
type FieldSchema = { name: string; type: string; settings: Settings };
type Choice = { value: string; label: string };
type ConstructionOption = {
    id: string;
    label: string;
    kind: 'text' | 'number' | 'bool' | 'list' | 'model' | 'choices' | 'callable';
    description: string | null;
    required: boolean;
    choices: string[] | null;
    mutuallyExclusiveWith: string[];
    integer: boolean;
};
type FieldType = { id: string; label: string; options: ConstructionOption[]; defaults: Settings };
type Catalog = { types: FieldType[]; models: Choice[] };
type Control = HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement;
type EditorRow = {
    element: HTMLElement;
    name: HTMLInputElement;
    type: HTMLSelectElement;
    panel: HTMLDetailsElement;
    up: HTMLButtonElement;
    down: HTMLButtonElement;
    schema: FieldSchema;
};

/** Edit ordered schema rows using only the supplied field construction metadata. */
export default class FieldSchemaEditorWidget extends BaseWidget {
    private lifecycle: AbortController | null = null;
    private catalog: Catalog = { types: [], models: [] };
    private rows: EditorRow[] = [];

    /** Read the Django form value and enable the editor when types are available. */
    public initialize(): void {
        this.destroy();
        if (!this.element) return;
        this.lifecycle = new AbortController();
        this.catalog = JSON.parse(this.element.dataset.schemaCatalog ?? '{"types":[],"models":[]}');
        const add = this.element.querySelector<HTMLButtonElement>('[data-schema-add]')!;
        add.disabled = !this.catalog.types.length;
        add.addEventListener('click', this.addField.bind(this), { signal: this.lifecycle.signal });
        this.onHistoryRestore();
    }

    /** Release the widget's root listener and any listeners on its rendered rows. */
    public destroy(): void {
        this.lifecycle?.abort();
        this.rows = [];
        this.element?.querySelector('[data-schema-rows]')?.replaceChildren();
    }

    /** Hydrate the rows from the hidden form input when history restores the host. */
    public onHistoryRestore(): void {
        const input = this.element?.querySelector<HTMLInputElement>('[data-schema-value]');
        if (!input) return;
        try {
            this.setValue(input.value);
        } catch (error) {
            if (!(error instanceof SyntaxError || error instanceof TypeError)) throw error;
            this.element!.querySelector<HTMLElement>('[data-schema-error]')!.hidden = false;
        }
    }

    /** Return a detached copy of the ordered schema for the widget lifecycle. */
    public getValue(): FieldSchema[] {
        return JSON.parse(JSON.stringify(this.rows.map(row => row.schema)));
    }

    /** Restore an array or its JSON form value without reapplying type defaults. */
    public setValue(value: unknown, emitChange: boolean = false): void {
        if (!this.element) return;
        const schema = typeof value === 'string' && value !== '' ? JSON.parse(value) : value;
        const fields = schema == null || schema === '' ? [] : schema;
        if (!Array.isArray(fields) || !fields.every(this.isSchemaField)) {
            throw new TypeError('Expected an ordered field schema.');
        }
        const list = this.element.querySelector<HTMLElement>('[data-schema-rows]')!;
        this.rows = fields.map(field => this.createRow(field));
        list.replaceChildren(...this.rows.map(row => row.element));
        this.sync(emitChange);
    }

    /** Validate the row envelope while retaining its registered settings as JSON. */
    private isSchemaField(value: unknown): value is FieldSchema {
        if (!value || typeof value !== 'object') return false;
        const field = value as Partial<FieldSchema>;
        return typeof field.name === 'string' && typeof field.type === 'string'
            && !!field.settings && typeof field.settings === 'object' && !Array.isArray(field.settings);
    }

    /** Append a blank row and focus the field name. */
    private addField(): void {
        const row = this.createRow({ name: '', type: '', settings: {} });
        this.rows.push(row);
        this.element!.querySelector('[data-schema-rows]')!.append(row.element);
        this.sync();
        row.name.focus();
    }

    /** Build the row controls and bind them to a copy of the supplied schema. */
    private createRow(field: FieldSchema): EditorRow {
        const template = this.element!.querySelector<HTMLTemplateElement>('[data-schema-row]')!;
        const element = template.content.firstElementChild!.cloneNode(true) as HTMLElement;
        const row: EditorRow = {
            element,
            name: element.querySelector('[data-schema-name]')!,
            type: element.querySelector('[data-schema-type]')!,
            panel: element.querySelector('[data-schema-options-panel]')!,
            up: element.querySelector('[data-schema-up]')!,
            down: element.querySelector('[data-schema-down]')!,
            schema: { name: field.name, type: field.type, settings: { ...field.settings } },
        };
        row.name.value = field.name;
        this.fillSelect(row.type, this.catalog.types.map(type => ({ value: type.id, label: type.label })), field.type);
        this.renderSettings(row);
        row.name.addEventListener('input', () => {
            row.schema.name = row.name.value.trim();
            this.sync();
        });
        row.type.addEventListener('change', () => this.changeType(row));
        row.up.addEventListener('click', () => this.move(row, -1));
        row.down.addEventListener('click', () => this.move(row, 1));
        element.querySelector('button[data-schema-remove]')!.addEventListener('click', () => this.remove(row));
        row.panel.addEventListener('invalid', () => { row.panel.open = true; }, true);
        return row;
    }

    /** Apply the newly selected type's defaults and rebuild its settings controls. */
    private changeType(row: EditorRow): void {
        row.schema.type = row.type.value;
        row.schema.settings = { ...this.catalog.types.find(type => type.id === row.type.value)?.defaults };
        this.renderSettings(row);
        row.panel.open = !row.panel.hidden;
        this.sync();
    }

    /** Move a row in storage and in the DOM while preserving unsaved settings input. */
    private move(row: EditorRow, offset: -1 | 1): void {
        const index = this.rows.indexOf(row);
        const neighbor = this.rows[index + offset];
        if (!neighbor) return;
        this.rows[index] = neighbor;
        this.rows[index + offset] = row;
        if (offset === -1) neighbor.element.before(row.element);
        else neighbor.element.after(row.element);
        this.sync();
        const button = offset === -1 ? row.up : row.down;
        (button.disabled ? row.name : button).focus();
    }

    /** Remove the row and keep keyboard focus inside the editor. */
    private remove(row: EditorRow): void {
        const index = this.rows.indexOf(row);
        this.rows.splice(index, 1);
        row.element.remove();
        this.sync();
        (this.rows[index]?.name ?? this.rows[index - 1]?.name
            ?? this.element!.querySelector<HTMLButtonElement>('[data-schema-add]'))?.focus();
    }

    /** Populate a selector and preserve a saved value absent from the current catalog. */
    private fillSelect(select: HTMLSelectElement, choices: Choice[], value: string): void {
        select.add(new Option(this.element!.dataset.choose, ''));
        for (const choice of choices) select.add(new Option(choice.label, choice.value));
        if (value && !choices.some(choice => choice.value === value)) {
            const unavailable = new Option(value, value);
            unavailable.disabled = true;
            select.add(unavailable);
        }
        select.value = value;
    }

    /** Render the selected type's options, leaving defaults without controls in storage. */
    private renderSettings(row: EditorRow): void {
        const container = row.panel.querySelector<HTMLElement>('[data-schema-options]')!;
        const options = this.catalog.types.find(type => type.id === row.schema.type)?.options ?? [];
        container.replaceChildren(...options.map(option => this.createSetting(row, option)));
        row.panel.hidden = options.length === 0;
    }

    /** Render one labeled construction setting and wire its typed value into the schema. */
    private createSetting(row: EditorRow, option: ConstructionOption): HTMLLabelElement {
        const label = document.createElement('label');
        label.className = 'grid min-w-0 gap-1 text-sm';
        label.textContent = option.label;
        const value = row.schema.settings[option.id];
        const control = this.createSettingControl(option, value);
        control.dataset.schemaSetting = option.id;
        control.required = option.required;
        control.addEventListener(
            control instanceof HTMLSelectElement ? 'change' : 'input',
            () => this.editSetting(row, option, control),
        );
        label.append(control);
        const hint = control instanceof HTMLTextAreaElement ? this.element!.dataset.listHint : '';
        const help = [option.description, hint].filter(Boolean).join(' ');
        if (help) {
            const description = document.createElement('span');
            description.className = 'block text-xs text-gray-500 dark:text-zinc-400';
            description.textContent = help;
            label.append(description);
        }
        return label;
    }

    /** Translate a construction input kind into a browser control and its initial value. */
    private createSettingControl(option: ConstructionOption, value: unknown): Control {
        const { kind } = option;
        if (kind === 'model' || kind === 'bool' || (kind === 'choices' && option.choices)) {
            const select = document.createElement('select');
            select.className = 'select w-full';
            const { yes, no } = this.element!.dataset;
            const choices = kind === 'model' ? this.catalog.models
                : kind === 'bool' ? [{ value: 'true', label: yes! }, { value: 'false', label: no! }]
                : option.choices!.map(choice => ({ value: choice, label: choice }));
            this.fillSelect(select, choices, String(value ?? ''));
            return select;
        }
        if (kind === 'list' || kind === 'choices') {
            const textarea = document.createElement('textarea');
            textarea.className = 'input w-full';
            textarea.rows = 2;
            textarea.placeholder = '[]';
            textarea.value = value == null ? '' : JSON.stringify(value);
            return textarea;
        }
        const input = document.createElement('input');
        input.className = 'input w-full';
        input.type = kind === 'number' ? 'number' : 'text';
        if (kind === 'number') input.step = option.integer ? '1' : 'any';
        input.value = typeof value === 'object' && value !== null ? JSON.stringify(value) : String(value ?? '');
        return input;
    }

    /** Store typed edits and retain the last valid value while a JSON array is incomplete. */
    private editSetting(row: EditorRow, option: ConstructionOption, control: Control): void {
        const raw = control.value;
        let value: unknown = raw;
        delete control.dataset.invalidList;
        if (control instanceof HTMLTextAreaElement && raw.trim()) {
            try {
                value = JSON.parse(raw);
            } catch {
                value = null;
            }
            if (!Array.isArray(value)) {
                control.dataset.invalidList = 'true';
                this.sync();
                return;
            }
        } else if (option.kind === 'number' && raw) {
            value = (control as HTMLInputElement).valueAsNumber;
        } else if (option.kind === 'bool' && raw) {
            value = raw === 'true';
        }
        if (typeof value === 'string' && (value === '' || (control instanceof HTMLTextAreaElement && !value.trim()))) {
            delete row.schema.settings[option.id];
        } else {
            row.schema.settings = { ...row.schema.settings, [option.id]: value };
        }
        this.sync();
    }

    /** Validate required collections and mutually exclusive settings with native form validity. */
    private validateSettings(row: EditorRow): void {
        const options = this.catalog.types.find(type => type.id === row.schema.type)?.options ?? [];
        const { invalidList, requiredList, conflictingSetting } = this.element!.dataset;
        const controls = row.panel.querySelectorAll<Control>('[data-schema-setting]');
        for (const [index, control] of controls.entries()) {
            const option = options[index];
            const value = row.schema.settings[option.id];
            let error = '';
            if (control.dataset.invalidList) {
                error = invalidList!;
            } else if (control instanceof HTMLTextAreaElement && option.required && (!Array.isArray(value) || !value.length)) {
                error = requiredList!;
            } else if (value && option.mutuallyExclusiveWith.some(key => row.schema.settings[key])) {
                error = conflictingSetting!;
            }
            control.setCustomValidity(error);
        }
    }

    /** Update validation, row actions, and the sole named form input before notifying clients. */
    private sync(emitChange: boolean = true): void {
        const root = this.element!;
        const input = root.querySelector<HTMLInputElement>('[data-schema-value]')!;
        const counts = new Map<string, number>();
        for (const { schema } of this.rows) counts.set(schema.name, (counts.get(schema.name) ?? 0) + 1);
        for (const [index, row] of this.rows.entries()) {
            row.up.disabled = index === 0;
            row.down.disabled = index === this.rows.length - 1;
            const duplicate = row.schema.name && counts.get(row.schema.name)! > 1;
            row.name.setCustomValidity(duplicate ? root.dataset.duplicateName! : '');
            this.validateSettings(row);
        }
        root.querySelector<HTMLElement>('[data-schema-error]')!.hidden = true;
        const value = JSON.stringify(this.rows.map(row => row.schema));
        const changed = input.value !== value;
        input.value = value;
        if (emitChange && changed) this.onChange();
    }
}
