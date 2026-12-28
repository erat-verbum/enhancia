import path from 'node:path';
import { pathToFileURL } from 'node:url';

const config = JSON.parse(process.env.ENHANCIA_LIVE_UI_CONFIG || '{}');
const playwrightModule = process.env.ENHANCIA_PLAYWRIGHT_MODULE
    || path.resolve(import.meta.dirname, '../frontend/node_modules/playwright/index.mjs');
const { chromium } = await import(pathToFileURL(playwrightModule).href);
const executablePath = process.env.PLAYWRIGHT_CHROMIUM_PATH || '/usr/bin/chromium';

function assert(condition, message) {
    if (!condition) {
        throw new Error(message);
    }
}

async function waitForText(locator, expected, timeout = 15000) {
    const deadline = Date.now() + timeout;
    let last = '';
    while (Date.now() < deadline) {
        try {
            last = (await locator.textContent({ timeout: 1000 })) || '';
            if (last.includes(expected)) {
                return last;
            }
        } catch (err) {
            // Keep polling until the panel/status element is rendered.
        }
        await new Promise((resolve) => setTimeout(resolve, 100));
    }
    throw new Error(`Expected text ${JSON.stringify(expected)}, last saw ${JSON.stringify(last)}`);
}

async function waitForCount(locator, expected, timeout = 15000) {
    const deadline = Date.now() + timeout;
    let last = -1;
    while (Date.now() < deadline) {
        try {
            last = await locator.count();
            if (last === expected) {
                return last;
            }
        } catch (err) {
            // Keep polling until the expected rows exist.
        }
        await new Promise((resolve) => setTimeout(resolve, 100));
    }
    throw new Error(`Expected ${expected} elements, last saw ${last}`);
}

const browser = await chromium.launch({
    executablePath,
    headless: true,
    args: ['--no-sandbox'],
});
const page = await browser.newPage({ viewport: { width: 1400, height: 1000 } });
const pageErrors = [];
page.on('pageerror', (err) => pageErrors.push(err.message));

try {
    await page.goto(`${config.jellyfinUrl}/web/index.html`, {
        waitUntil: 'networkidle',
        timeout: 60000,
    });
    await page.locator('#txtManualName').waitFor({ state: 'visible', timeout: 30000 });
    await page.locator('#txtManualName').fill(config.username);
    await page.locator('#txtManualPassword').fill(config.password);
    await page.getByRole('button', { name: /Sign In/i }).click();
    await page.waitForURL(/#\/home/, { timeout: 30000 });
    await page.goto(
        `${config.jellyfinUrl}/web/index.html#/details?id=${encodeURIComponent(config.itemId)}`,
        { waitUntil: 'networkidle', timeout: 60000 },
    );

    const detailButton = page.locator('.enhancia-detail-button');
    await detailButton.waitFor({ state: 'visible', timeout: 30000 });
    const placement = await detailButton.evaluate((element) => {
        const row = element.closest('.mainDetailButtons');
        if (!row) {
            return null;
        }
        const buttons = Array.from(row.querySelectorAll('button'));
        return {
            index: buttons.indexOf(element),
            ratingIndex: buttons.findIndex((button) => button.classList.contains('btnUserRating')),
            moreIndex: buttons.findIndex((button) => button.classList.contains('btnMoreCommands'))
        };
    });
    assert(placement !== null, 'Enhancia action button is not in mainDetailButtons');
    assert(
        placement.ratingIndex >= 0
            && placement.moreIndex >= 0
            && placement.index > placement.ratingIndex
            && placement.index < placement.moreIndex,
        `Enhancia action button placement is wrong: ${JSON.stringify(placement)}`,
    );
    assert((await page.locator('.enhancia-panel').count()) === 0, 'Panel should start collapsed');
    await detailButton.click();

    const panel = page.locator('.enhancia-panel');
    await panel.waitFor({ state: 'visible', timeout: 30000 });
    await waitForText(panel.locator('[data-role="status"]'), 'Not queued');

    await page.keyboard.press('Escape');
    await waitForCount(page.locator('.enhancia-panel'), 0);
    assert(
        await detailButton.evaluate((element) => document.activeElement === element),
        'Escape did not return focus to the Enhancia action icon',
    );
    await detailButton.click();
    await panel.waitFor({ state: 'visible', timeout: 30000 });
    await panel.locator('[data-role="close"]').click();
    await waitForCount(page.locator('.enhancia-panel'), 0);
    assert(
        await detailButton.evaluate((element) => document.activeElement === element),
        'Close button did not return focus to the Enhancia action icon',
    );
    await detailButton.click();
    await panel.waitFor({ state: 'visible', timeout: 30000 });
    await waitForText(panel.locator('[data-role="status"]'), 'Not queued');
    const pipelineOption = panel.locator(
        `select[data-role="pipeline"] option[value="${config.pipelineId}"]`,
    );
    await pipelineOption.waitFor({ state: 'attached', timeout: 10000 });
    assert(
        ((await pipelineOption.textContent()) || '').includes('Upscale Display'),
        'Pipeline display name was not shown in the panel',
    );

    if (config.sourceId) {
        const sourceField = panel.locator('[data-role="source-field"]');
        const sourceSelect = panel.locator('select[data-role="source"]');
        await sourceField.waitFor({ state: 'visible', timeout: 10000 });
        const sourceOption = sourceSelect.locator(`option[value="${config.sourceId}"]`);
        await sourceOption.waitFor({ state: 'attached', timeout: 10000 });
        const sourceLabel = ((await sourceOption.textContent()) || '').trim();
        assert(
            sourceLabel.length > 0 && !sourceLabel.includes('.mkv'),
            `Source file display name should use the Jellyfin name without an extension: ${JSON.stringify(sourceLabel)}`,
        );
        await sourceSelect.selectOption(config.sourceId);
        assert(
            (await sourceSelect.inputValue()) === config.sourceId,
            'Selected Jellyfin source file was not kept in the source picker',
        );
    }
    await panel.locator('select[data-role="pipeline"]').selectOption(config.pipelineId);
    const priorityCheckbox = panel.locator('input[data-role="priority"]');
    if (config.queue === 'priority') {
        await priorityCheckbox.check();
    } else {
        await priorityCheckbox.uncheck();
    }
    assert(
        (await priorityCheckbox.isChecked()) === (config.queue === 'priority'),
        'Priority checkbox did not retain the requested queue state',
    );
    await panel.locator('[data-role="add"]').click();

    const badgeText = await waitForText(panel.locator('[data-role="status"]'), 'Processing');
    assert(badgeText.includes('Processing'), `Unexpected status badge: ${badgeText}`);
    await panel.locator('[data-role="add-section"]').waitFor({ state: 'hidden', timeout: 15000 });
    await panel.locator('.enhancia-job-row').first().waitFor({ state: 'visible', timeout: 15000 });
    await waitForText(panel.locator('[data-role="job-title"]').first(), 'Upscale Display');
    const priorityBadge = panel.locator('[data-role="priority-badge"]').first();
    if (config.queue === 'priority') {
        await priorityBadge.waitFor({ state: 'visible', timeout: 10000 });
        assert(
            ((await priorityBadge.textContent()) || '').includes('Priority'),
            'Active priority job did not show a priority badge',
        );
        assert(
            (await priorityBadge.locator('svg').count()) === 1,
            'Priority badge did not include a tickmark',
        );
    } else {
        assert(!(await priorityBadge.isVisible()), 'Normal job should not show a priority badge');
    }
    assert(
        (await detailButton.locator('.enhancia-icon-badge').textContent()) === '1',
        'Active job badge was not shown on the Enhancia action button',
    );

    const cancelButton = panel.locator('[data-role="cancel"]');
    await cancelButton.waitFor({ state: 'visible', timeout: 10000 });
    await cancelButton.click();
    await waitForText(cancelButton, 'Confirm cancel');
    const keepButton = panel.locator('[data-role="keep-job"]');
    await keepButton.waitFor({ state: 'visible', timeout: 10000 });
    await keepButton.click();
    await waitForText(cancelButton, 'Cancel job');
    assert(
        !(await keepButton.isVisible()),
        'Keep button remained visible after keeping the job',
    );
    await cancelButton.click();
    await waitForText(cancelButton, 'Confirm cancel');
    await cancelButton.click();
    await waitForText(panel.locator('[data-role="status"]'), 'Cancelled');
    await waitForText(panel.locator('[data-role="add-title"]'), 'Add to queue');
    await panel.locator('[data-role="message"]').waitFor({ state: 'hidden', timeout: 10000 });
    assert(
        !(await detailButton.evaluate((element) => element.classList.contains('enhancia-has-active'))),
        'Active badge remained after cancelling the job',
    );

    if (config.series && config.series.itemId) {
        const expected = config.series.episodeCount;
        await page.goto(
            `${config.jellyfinUrl}/web/index.html?series=1#/details?id=${encodeURIComponent(config.series.itemId)}`,
            { waitUntil: 'networkidle', timeout: 60000 },
        );
        const seriesButton = page.locator('.enhancia-detail-button');
        await seriesButton.waitFor({ state: 'visible', timeout: 30000 });
        await seriesButton.click();
        const seriesPanel = page.locator('.enhancia-panel');
        await seriesPanel.waitFor({ state: 'visible', timeout: 30000 });
        await waitForText(seriesPanel.locator('[data-role="status"]'), 'Not queued');
        const seriesAdd = seriesPanel.locator('[data-role="add"]');
        await waitForText(seriesAdd, `Add ${expected} episodes to the queue`);
        await seriesAdd.click();
        await waitForText(
            seriesPanel.locator('[data-role="status"]'),
            `Processing ${expected} of ${expected}`,
        );
        await waitForCount(seriesPanel.locator('.enhancia-job-row'), expected);
        await seriesPanel.locator('[data-role="add-section"]').waitFor({ state: 'hidden', timeout: 15000 });
        assert(
            (await seriesPanel.locator('[data-role="priority-badge"]:visible').count()) === 0,
            'Normal series jobs should not show priority badges',
        );

        let remaining = expected;
        while (remaining > 0) {
            const row = seriesPanel.locator('.enhancia-job-row').first();
            await row.waitFor({ state: 'visible', timeout: 15000 });
            const rowCancel = row.locator('[data-role="cancel"]');
            await rowCancel.click();
            await waitForText(rowCancel, 'Confirm cancel');
            await rowCancel.click();
            remaining -= 1;
            if (remaining > 0) {
                await waitForText(
                    seriesPanel.locator('[data-role="status"]'),
                    `Processing ${remaining} of ${expected}`,
                );
                await waitForCount(seriesPanel.locator('.enhancia-job-row'), remaining);
            } else {
                await waitForText(seriesPanel.locator('[data-role="status"]'), 'Cancelled');
                await waitForText(seriesPanel.locator('[data-role="add-title"]'), 'Add to queue');
                await seriesPanel.locator('[data-role="message"]').waitFor({ state: 'hidden', timeout: 10000 });
            }
        }
        assert(
            !(await seriesButton.evaluate((element) => element.classList.contains('enhancia-has-active'))),
            'Active badge remained on the series action icon after cancelling all episodes',
        );
    }

    assert(pageErrors.length === 0, `Browser page errors: ${pageErrors.join('; ')}`);
    console.log(
        JSON.stringify({
            ok: true,
            panelText: ((await panel.innerText()) || '').replace(/\s+/g, ' ').trim(),
        }),
    );
} catch (err) {
    console.error(`Jellyfin browser UI check failed: ${err && err.message ? err.message : err}`);
    console.error(`Page errors: ${pageErrors.join('; ')}`);
    process.exitCode = 1;
} finally {
    await browser.close();
}
