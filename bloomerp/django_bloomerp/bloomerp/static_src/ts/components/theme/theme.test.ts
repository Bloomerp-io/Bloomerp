import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

import { normalizeThemePreference, resolveEffectiveTheme, THEME_PREFERENCES } from './theme.ts';

test('normalizes supported and invalid stored preferences', () => {
    assert.equal(normalizeThemePreference('light'), 'light');
    assert.equal(normalizeThemePreference('dark'), 'dark');
    assert.equal(normalizeThemePreference('auto'), 'auto');
    assert.equal(normalizeThemePreference('christmas'), 'christmas');
    assert.equal(normalizeThemePreference('sepia'), 'auto');
    assert.equal(normalizeThemePreference(null), 'auto');
});

test('resolves explicit themes independently of the system preference', () => {
    assert.equal(resolveEffectiveTheme('light', true), 'light');
    assert.equal(resolveEffectiveTheme('dark', false), 'dark');
});

test('resolves automatic theme from the current system preference', () => {
    assert.equal(resolveEffectiveTheme('auto', true), 'dark');
    assert.equal(resolveEffectiveTheme('auto', false), 'light');
});

test('keeps Christmas in the light color scheme regardless of system preference', () => {
    assert.equal(resolveEffectiveTheme('christmas', false), 'light');
    assert.equal(resolveEffectiveTheme('christmas', true), 'light');
});

test('pre-paint styling matches the theme provider for saved preferences', () => {
    const template = readFileSync(
        new URL('../../../../templates/snippets/styles.html', import.meta.url),
        'utf8',
    );
    const script = template.match(/<script>([\s\S]*?)<\/script>/)?.[1];
    assert.ok(script, 'Expected an inline theme initialization script');

    for (const storedPreference of [...THEME_PREFERENCES, 'invalid', null]) {
        for (const systemPrefersDark of [true, false]) {
            const preference = normalizeThemePreference(storedPreference);
            const scheme = resolveEffectiveTheme(preference, systemPrefersDark);
            const darkClasses = new Map<string, boolean>();
            const root = {
                dataset: {},
                style: {},
                classList: { toggle: (name: string, active: boolean): void => {
                    darkClasses.set(name, active);
                } },
            };
            runInNewContext(script, {
                document: { documentElement: root },
                window: {
                    localStorage: { getItem: () => storedPreference },
                    matchMedia: () => ({ matches: systemPrefersDark }),
                },
            });
            assert.deepEqual(root.dataset, { theme: scheme, themePreference: preference });
            assert.deepEqual(root.style, { colorScheme: scheme });
            assert.equal(darkClasses.get('dark'), scheme === 'dark');
        }
    }
});
