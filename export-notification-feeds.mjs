#!/usr/bin/env node
// gov_glance_notifications/export-notification-feeds.mjs
//
// Exports the app's feed lists to notification-feeds.json for the
// notification pollers (poll_api_feeds.py, poll_feeds.py), so they check
// exactly the feeds the app shows, filed under the same notification topics.
// Four countries, each from its own config in the app's src/utils/:
//
//   us  feedsConfig.js                feedsConfig
//   ca  canadaFeedsConfig.js          canadaFeedsConfig
//   mx  mexicoFeedsConfig.js          mexicoFeedsConfig
//   uk  unitedKingdomFeedsConfig.js   unitedKingdomFeedsConfig
//
// Each feed records its country, schema, table and the column filters it
// applies; the poller sends a country's items to that country's FCM topics
// ("v2-CanadaLegislativeNews"). Lives in the notifications project; it only
// reads the app's files. Run it whenever any of those configs change:
//
//   node export-notification-feeds.mjs
//   node export-notification-feeds.mjs --config <path to feedsConfig.js> --out <output.json>
//
// Defaults: --config is the app's feedsConfig.js at
// ~/Desktop/GovGlanceMobile/GovGlanceMobile; the other countries' configs are
// read from the same folder. --out is src/notification-feeds.json next to this
// script.
//
// What it keeps: every feed with an apiEndpoint in a section that has a
// notification topic. What it drops: viewall/member cards, committee feeds (a
// different endpoint), the "recent" and "specialReports" sections, sections
// without a topic (immigration), province and state update lists (objects, not
// feed lists), feeds with a filter column but no value (they would fetch the
// whole table), and duplicates (the same request filed twice in one topic and
// country, including skip=1, skip=2... pagination copies).
import fs from 'fs';
import os from 'os';
import path from 'path';
import { fileURLToPath, pathToFileURL } from 'url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const DEFAULT_CONFIG = path.join(os.homedir(), 'Desktop/GovGlanceMobile/GovGlanceMobile/src/utils/feedsConfig.js');
const DEFAULT_OUTPUT = path.join(HERE, 'src', 'notification-feeds.json');

// --config <path> and --out <path>; "~" expands to the home folder.
function argValue(flag, fallback) {
  const index = process.argv.indexOf(flag);
  const value = index !== -1 ? process.argv[index + 1] : null;
  if (!value) return fallback;
  return path.resolve(value.replace(/^~(?=$|\/)/, os.homedir()));
}

const CONFIG_PATH = argValue('--config', DEFAULT_CONFIG);
const UTILS_DIR = path.dirname(CONFIG_PATH);

// Countries: their config file (next to feedsConfig.js), its export, and the
// schema their feeds default to.
const COUNTRIES = [
  { code: 'us', file: path.basename(CONFIG_PATH), exportName: 'feedsConfig', schema: 'united_states_of_america' },
  { code: 'ca', file: 'canadaFeedsConfig.js', exportName: 'canadaFeedsConfig', schema: 'canada' },
  { code: 'mx', file: 'mexicoFeedsConfig.js', exportName: 'mexicoFeedsConfig', schema: 'mexico' },
  { code: 'uk', file: 'unitedKingdomFeedsConfig.js', exportName: 'unitedKingdomFeedsConfig', schema: 'united_kingdom' },
];
const OUTPUT_PATH = argValue('--out', DEFAULT_OUTPUT);

// feedsConfig section -> notification topic. `topic` is the value written to
// notifications.topic; push_topics.py maps it to the FCM topic in `topicName`.
// Must match TOPIC_CATALOG in notificationTopics.js.
const SECTION_TOPICS = {
  legislative: { topic: 'Legislative', topicName: 'LegislativeNews' },
  executive: { topic: 'Executive', topicName: 'ExecutiveNews' },
  whitehouse: { topic: 'Executive', topicName: 'ExecutiveNews' },
  judicial: { topic: 'Judicial', topicName: 'JudicialNews' },
  cyber: { topic: 'Cyber', topicName: 'CyberNews' },
  defense: { topic: 'Defense', topicName: 'DefenseNews' },
  elections: { topic: 'Elections', topicName: 'ElectionNews' },
  economy: { topic: 'Economy', topicName: 'EconomyNews' },
  environment: { topic: 'Environment', topicName: 'EnvironmentNews' },
  foreignAffairs: { topic: 'Foreign Affairs', topicName: 'ForeignAffairsNews' },
  health: { topic: 'Health', topicName: 'HealthNews' },
  infrastructure: { topic: 'Infrastructure', topicName: 'InfrastructureNews' },
  justice: { topic: 'Justice', topicName: 'JusticeNews' },
  science: { topic: 'Science & Tech', topicName: 'ScienceTechNews' },
  regulations: { topic: 'Regulations', topicName: 'RegulationsNews' },
  spending: { topic: 'Spending', topicName: 'SpendingNews' },
};

const SKIPPED_TYPES = new Set(['viewall', 'member']);

// The config files are ES modules in a project Node treats as CommonJS, so
// each is imported from a temporary .mjs copy. None has imports of its own.
async function loadConfig(country) {
  const file = path.join(UTILS_DIR, country.file);
  if (!fs.existsSync(file)) {
    throw new Error(`${country.file} not found at ${file}. Pass feedsConfig.js's path with --config.`);
  }
  const source = fs.readFileSync(file, 'utf8');
  const tempFile = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'feeds-')), `${country.code}.mjs`);
  fs.writeFileSync(tempFile, source);
  const module = await import(pathToFileURL(tempFile).href);
  if (!module[country.exportName]) {
    throw new Error(`${country.file} has no export named ${country.exportName}.`);
  }
  return module[country.exportName];
}

// A section's entries flattened: carousel items are pulled out of their carousel.
function flattenSection(entries) {
  const feeds = [];
  entries.forEach((entry) => {
    if (entry.type === 'carousel' && Array.isArray(entry.carouselItems)) {
      entry.carouselItems.forEach((item) => feeds.push({ ...item, parent: entry }));
    } else {
      feeds.push(entry);
    }
  });
  return feeds;
}

// Request params with skip removed, keys sorted, so equal requests compare equal.
function normalizeParams(apiEndpoint) {
  const params = new URLSearchParams(apiEndpoint.replace(/^[&?]/, ''));
  params.delete('skip');
  params.sort();
  return params;
}

function feedKind(params) {
  if (params.has('committee') || params.has('chamber')) return 'committee';
  if (params.has('schema') && params.has('table')) return 'table';
  if (params.has('table_name') && params.has('agency')) return 'agency';
  return 'unknown';
}

// The database table a feed reads. Agency feeds name it with table_name.
function feedTable(params, kind) {
  return kind === 'agency' ? params.get('table_name') : params.get('table');
}

// Column filters the feed applies to its table, as [{ column, value }]. Agency
// feeds filter the table's `agency` column; table feeds may filter one column
// with filter_column / filter_string. An empty list means every row.
function feedFilters(params, kind) {
  if (kind === 'agency') return [{ column: 'agency', value: params.get('agency') }];
  const column = params.get('filter_column');
  const value = params.get('filter_string');
  return column && value !== null ? [{ column, value }] : [];
}

// A filter_column with no filter_string: the API ignores it and returns the
// whole table (UK Export Finance does this), which as a notification feed
// would announce every row of the table under its topic.
function brokenFilter(params) {
  return params.has('filter_column') && !params.get('filter_string');
}

async function main() {
  const feeds = [];
  const seen = new Set();
  const keys = new Set();
  const dropped = { noTopic: 0, cardType: 0, committee: 0, unknown: 0, brokenFilter: 0, duplicate: 0 };

  for (const country of COUNTRIES) {
    const feedsConfig = await loadConfig(country);

    for (const [section, entries] of Object.entries(feedsConfig)) {
      // house / senate hold committee objects; provinces / states hold lists
      // of update feeds per region.
      if (!Array.isArray(entries)) continue;
      const topic = SECTION_TOPICS[section];

      for (const feed of flattenSection(entries)) {
        if (!feed.apiEndpoint) continue;
        if (!topic) { dropped.noTopic += 1; continue; }
        if (SKIPPED_TYPES.has(feed.type)) { dropped.cardType += 1; continue; }

        const params = normalizeParams(feed.apiEndpoint);
        const kind = feedKind(params);
        if (kind === 'committee') { dropped.committee += 1; continue; }
        if (kind === 'unknown') { dropped.unknown += 1; continue; }
        if (brokenFilter(params)) { dropped.brokenFilter += 1; continue; }

        const query = params.toString();
        const dedupeKey = `${country.code}|${topic.topicName}|${query}`;
        if (seen.has(dedupeKey)) { dropped.duplicate += 1; continue; }
        seen.add(dedupeKey);

        // Feed ids repeat across sections ("cra" in executive and economy), so
        // the key is made unique with the section and, if needed, a counter.
        let key = `${country.code}:${section}:${feed.id || query}`;
        for (let n = 2; keys.has(key); n += 1) key = `${country.code}:${section}:${feed.id || query}-${n}`;
        keys.add(key);

        feeds.push({
          key,
          country: country.code,
          section,
          topic: topic.topic,
          topicName: topic.topicName,
          name: feed.feedName || feed.title || feed.name || '',
          kind,
          params: query,
          schema: params.get('schema') || country.schema,
          table: feedTable(params, kind) || '',
          filters: feedFilters(params, kind),
        });
      }
    }
  }

  const output = {
    generatedAt: new Date().toISOString(),
    source: COUNTRIES.map((country) => path.join(UTILS_DIR, country.file)),
    feeds,
  };
  fs.mkdirSync(path.dirname(OUTPUT_PATH), { recursive: true });
  fs.writeFileSync(OUTPUT_PATH, `${JSON.stringify(output, null, 2)}\n`);

  const byTopic = {};
  const byCountry = {};
  feeds.forEach((f) => {
    byTopic[f.topic] = (byTopic[f.topic] || 0) + 1;
    byCountry[f.country] = (byCountry[f.country] || 0) + 1;
  });
  console.log(`Wrote ${feeds.length} feeds to ${OUTPUT_PATH}`);
  console.log('By country:', byCountry);
  console.log('By topic:', byTopic);
  console.log('By kind:', feeds.reduce((acc, f) => ({ ...acc, [f.kind]: (acc[f.kind] || 0) + 1 }), {}));
  console.log('Dropped:', dropped);
}

main().catch((err) => {
  console.error(err.message || err);
  process.exit(1);
});
