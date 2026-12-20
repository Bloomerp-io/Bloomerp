export const THEME_STORAGE_KEY = 'bloomerp_theme_preference';

export const THEME_PREFERENCES = ['light', 'dark', 'auto', 'christmas'] as const;

export type ThemePreference = typeof THEME_PREFERENCES[number];
export type EffectiveTheme = 'light' | 'dark';

/** Read a supported saved preference, falling back to the system setting. */
export function normalizeThemePreference(value: string | null): ThemePreference {
    return THEME_PREFERENCES.includes(value as ThemePreference)
        ? value as ThemePreference
        : 'auto';
}

/** Resolve the color scheme independently of the optional seasonal palette. */
export function resolveEffectiveTheme(
    preference: ThemePreference,
    systemPrefersDark: boolean,
): EffectiveTheme {
    if (preference === 'auto') {
        return systemPrefersDark ? 'dark' : 'light';
    }
    return preference === 'dark' ? 'dark' : 'light';
}
