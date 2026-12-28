import fs from 'node:fs';
import path from 'node:path';
import { expect, test } from '@playwright/test';

const repoRoot = path.resolve(import.meta.dirname, '../..');
const read = (relativePath: string) =>
  fs.readFileSync(path.join(repoRoot, relativePath), 'utf8');

const markPaths = [
  'M3.8 20.2 14 10',
  'M17.5 2.4Q17.5 5.8 20.9 5.8Q17.5 5.8 17.5 9.2Q17.5 5.8 14.1 5.8Q17.5 5.8 17.5 2.4Z',
  'M10.8 2.5Q10.8 4.3 12.6 4.3Q10.8 4.3 10.8 6.1Q10.8 4.3 9 4.3Q10.8 4.3 10.8 2.5Z',
  'M20.6 10.9Q20.6 12.6 22.3 12.6Q20.6 12.6 20.6 14.3Q20.6 12.6 18.9 12.6Q20.6 12.6 20.6 10.9Z',
];

test('Enhancia wand-and-sparkles mark is consistent across surfaces', () => {
  const surfaces = [
    'branding/enhancia-mark.svg',
    'branding/enhancia-logo.svg',
    'branding/enhancia-icon.svg',
    'branding/enhancia-plugin-banner.svg',
    'frontend/public/enhancia-icon.svg',
    'frontend/src/lib/components/Icon.svelte',
    'jellyfin-plugin/Enhancia.Plugin/Web/enhancia.js',
    'jellyfin-plugin/Enhancia.Plugin/Configuration/config.html',
  ];
  for (const surface of surfaces) {
    const content = read(surface);
    for (const markPath of markPaths) {
      expect(content, `${surface} should contain ${markPath}`).toContain(markPath);
    }
  }
  expect(read('frontend/public/enhancia-icon.svg')).toBe(
    read('branding/enhancia-icon.svg'),
  );
});
