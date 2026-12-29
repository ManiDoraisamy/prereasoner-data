// A picked or dropped file as the sheets a question reads (lib/xlsx-reader.js, with lib/shared.js's CSV reading): what
// stands between its cells, its encoding, its decimal commas, and what is refused. Until 2026-12-24 a file saved by Excel
// in much of Europe was read as one column, and the accents of Excel's plain CSV were lost.
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const lib = process.env.FILE_READER_LIB || path.join(__dirname, '..', 'public', 'lib');
const XLSX = require('../public/vendor/xlsx-0.20.3.full.min.js');
for (const name of ['upload-limits.js', 'number-format.js', 'workbook-import.js']) require(path.join(lib, name));
// The workbook reader (lib/xlsx-worker.js), which the page hands a file's bytes: `read` holds what it was handed.
const read = [];
class Worker {
  postMessage(data) { read.push(Buffer.from(data.buffer)); const answer = WORKBOOK_IMPORT.convert(data, XLSX, UPLOAD_LIMITS); queueMicrotask(() => this.onmessage({data: answer})); }
  terminate() {}
}
// What the browser reads of a page's character written by its name or its number.
const document = {createElement: () => ({set innerHTML(written) {
  const [, number, hex] = /^&#(?:(\d+)|x([\da-f]+));$/i.exec(written) || [];
  this.value = number || hex ? String.fromCodePoint(number ? Number(number) : parseInt(hex, 16)) : {'&uuml;': 'ü', '&euro;': '€', '&pound;': '£'}[written] || written;
}})};
// The page's scripts in the order it loads them, over a window of their own.
function page(language = 'en-US') {
  const window = {navigator: {language}, location: {hostname: 'chat.prereasoner.com', search: ''}, URLSearchParams, TextDecoder, TextEncoder, Uint8Array, console,
    Worker, document, setTimeout, clearTimeout};
  window.window = window;
  vm.createContext(window);
  for (const name of ['shared.js', 'upload-limits.js', 'xlsx-reader.js']) vm.runInContext(fs.readFileSync(path.join(lib, name), 'utf8'), window, {filename: name});
  return window;
}
const reader = language => page(language).XLSX_READER;
// A file as the browser gives it.
const file = (name, bytes) => { const held = Buffer.isBuffer(bytes) ? bytes : Buffer.from(bytes, 'utf8');
  return {name, size: held.length, arrayBuffer: async () => new Uint8Array(held).buffer, text: async () => held.toString('utf8')}; };
const latin = text => Buffer.from(text, 'latin1');

(async () => {
  let checks = 0;
  const reads = async (what, bytes, expected, language) => { checks++; assert.strictEqual(await reader(language).readText(file('a.csv', bytes)), expected, what); };
  const refuses = async (what, name, bytes, words) => { checks++; await assert.rejects(reader().readFile(file(name, bytes)), error => { assert.strictEqual(error.message, words, what); return true; }, what); };

  // ---- a comma-separated file is the text it was, to the byte: what was measured on it holds
  for (const [what, text] of [
    ['a plain file', 'city,amount\nParis,120\nLyon,60'],
    ['Windows line ends, quotes, an empty line at the end', 'city,note\r\n"Paris, FR","he said ""no"""\r\nLyon,\r\n'],
    ['semicolons inside its cells', 'name,tags\nAda,a;b\nBo,c;d;e'],
    ['a list and a decimal comma, quoted', 'name,scores\nAda,"1,50"\nBo,"3,4,5"'],
    ['one column', 'name\nAda\nBo'],
    ['one column of sentences with commas', 'note\n"Paris, then Lyon"\n"Rome, Milan, Turin"'],
    ['accents, in UTF-8', 'name,city\nMüller,Zürich\n売上,東京'],
    ['a damaged byte beside words that read', Buffer.concat([Buffer.from('name,city\nMüller,Zürich\nAda,Par'), Buffer.from([0xFF]), Buffer.from('is')])],
  ]) await reads(what, text, Buffer.isBuffer(text) ? text.toString('utf8') : text);

  // ---- what stands between the cells
  await reads('semicolons, as Excel saves a CSV where the comma is the decimal mark', 'Name;Stadt\nMüller;Berlin\nSchmidt;Köln', 'Name,Stadt\nMüller,Berlin\nSchmidt,Köln');
  await reads('a comma and a quote inside a cell between semicolons', 'Name;Ort\n"Smith, J";"12"" Rohr"\nBo;Bonn', 'Name,Ort\n"Smith, J","12"" Rohr"\nBo,Bonn');
  await reads('tabs, as Excel saves "Text"', 'name\tcity\nAda\tParis, FR\nBo\tLyon', 'name,city\nAda,"Paris, FR"\nBo,Lyon');
  await reads('bars', 'name|city\nAda|Paris\nBo|Lyon', 'name,city\nAda,Paris\nBo,Lyon');
  await reads('the mark the file names on its first line', 'sep=;\r\nname;note\r\nAda;a, b, c\r\nBo;d, e, f', 'name,note\nAda,"a, b, c"\nBo,"d, e, f"');
  await reads('a line break inside a cell between semicolons', 'name;note\nAda;"one\ntwo"\nBo;x', 'name,note\nAda,"one\ntwo"\nBo,x');
  await reads('more semicolons in the cells than lines alike by them', 'name,note\nAda,a;b;c\nBo,d;e\nCy,f', 'name,note\nAda,a;b;c\nBo,d;e\nCy,f');

  // one line with such a mark in it does not make it what stands between the cells: a list of comments became two columns
  await reads('one column, a semicolon in one line', 'comment\nGreat service\nFast delivery; thanks\nToo expensive\nOK', 'comment\nGreat service\nFast delivery; thanks\nToo expensive\nOK');
  await reads('one column, bars in some lines', 'path\nHome | Shoes | Men\nHome | Shoes\nHome', 'path\nHome | Shoes | Men\nHome | Shoes\nHome');
  // the blank line between a sheet's blocks, and the indent of a label, are read by the engine
  await reads('blocks between semicolons', 'Region;Betrag\nNord;\n  Lampen;120\n  Tische;60\n\nSued;\n  Lampen;30', 'Region,Betrag\nNord,\n  Lampen,120\n  Tische,60\n\nSued,\n  Lampen,30');

  // ---- its encoding: Excel's plain "CSV" is written in the code page of the person's own language
  await reads('Western Europe', latin('name,city\nMüller,Zürich\nGarçon,Orléans'), 'name,city\nMüller,Zürich\nGarçon,Orléans');
  await reads('Western Europe, between semicolons, as Excel in German saves it', latin('Name;Betrag\nMüller;1,50\nKöhler;2,75'), 'Name,Betrag\nMüller,1.50\nKöhler,2.75', 'de-DE');
  await reads('Polish', Buffer.concat([latin('miasto,suma\n'), Buffer.from([0xA3, 0xF3, 0x64, 0x9F]), latin(',5')]), 'miasto,suma\nŁódź,5', 'pl-PL');
  await reads('Russian', Buffer.concat([latin('city,sum\n'), Buffer.from([0xCE, 0xEC, 0xF1, 0xEA]), latin(',5')]), 'city,sum\nОмск,5', 'ru');
  await reads('Japanese', Buffer.concat([latin('item,sum\n'), Buffer.from([0x94, 0x84, 0x8F, 0xE3]), latin(',5')]), 'item,sum\n売上,5', 'ja-JP');
  await reads('Excel\'s "Unicode Text", UTF-16 between tabs', Buffer.concat([Buffer.from([0xFF, 0xFE]), Buffer.from('name\tcity\nMüller\t東京\nBo\tLyon', 'utf16le')]), 'name,city\nMüller,東京\nBo,Lyon');
  await reads('UTF-8 with its mark', Buffer.concat([Buffer.from([0xEF, 0xBB, 0xBF]), Buffer.from('name,city\nMüller,Zürich')]), 'name,city\nMüller,Zürich');

  // ---- decimals: the engine reads "1,500" as fifteen hundred and "1.234,50" as words
  await reads('decimal commas', 'Artikel;Preis\nA;1,50\nB;2,75\nC;10', 'Artikel,Preis\nA,1.50\nB,2.75\nC,10');
  await reads('decimal commas and grouping points, with a currency', 'Artikel;Preis\nA;1.234,50 €\nB;2,75 €\nC;12.345.678,00 €', 'Artikel,Preis\nA,1234.50 €\nB,2.75 €\nC,12345678.00 €');
  await reads('three decimals, where another column shows the notation', 'Artikel;Preis;Gewicht\nA;1,50;1,500\nB;2,75;0,125', 'Artikel,Preis,Gewicht\nA,1.50,1.500\nB,2.75,0.125');
  await reads('negative and per cent', 'Monat;Anteil\nJan;-1,5 %\nFeb;25,25 %', 'Monat,Anteil\nJan,-1.5 %\nFeb,25.25 %');
  await reads('a header is left as it is', 'Artikel;1,5 l\nA;1,50\nB;2,75', 'Artikel,"1,5 l"\nA,1.50\nB,2.75');
  await reads('decimal points stay', 'item;price;n\nA;1.50;1,500\nB;2.75;2,750', 'item,price,n\nA,1.50,"1,500"\nB,2.75,"2,750"');
  await reads('a list stays', 'Name;Noten;Preis\nA;3,4,5;1,50\nB;1,2;2,75', 'Name,Noten,Preis\nA,"3,4,5",1.50\nB,"1,2",2.75');
  await reads('telephones and addresses stay', 'Name;Telefon;Host;Preis\nA;030 123 456;10.20.30.40;1,50\nB;040 222 333;10.20.30.41;2,75',
    'Name,Telefon,Host,Preis\nA,030 123 456,10.20.30.40,1.50\nB,040 222 333,10.20.30.41,2.75');
  await reads('dates stay', 'Tag;Preis\n12.05.2024;1,50\n13.05.2024;2,75', 'Tag,Preis\n12.05.2024,1.50\n13.05.2024,2.75');
  await reads('nothing shows the notation: groups of three stay', 'item;n\nA;1,500\nB;2,750', 'item,n\nA,"1,500"\nB,"2,750"');
  // a point in a column beside them is no decimal point: one item number kept every decimal comma of the file
  await reads('item numbers', 'Nr;Position;Menge;Preis\n1.1;Erdarbeiten;1,5;1.250,00\n1.2;Beton;12,25;980,50', 'Nr,Position,Menge,Preis\n1.1,Erdarbeiten,1.5,1250.00\n1.2,Beton,12.25,980.50');
  await reads('months', 'Monat;Umsatz\n01.2024;1.250,50\n02.2024;980,25', 'Monat,Umsatz\n01.2024,1250.50\n02.2024,980.25');
  await reads('times', 'Uhrzeit;Betrag\n12.30;1,50\n13.45;2,75', 'Uhrzeit,Betrag\n12.30,1.50\n13.45,2.75');
  await reads('days', 'Tag;Betrag\n24.12.;1,50\n25.12.;2,75', 'Tag,Betrag\n24.12.,1.50\n25.12.,2.75');
  await reads('short dates', 'Tag;Betrag\n24.12.24;1,50\n25.12.24;2,75', 'Tag,Betrag\n24.12.24,1.50\n25.12.24,2.75');
  await reads('versions', 'Version;Dauer\n2.10;1,500\n2.11;2,75', 'Version,Dauer\n2.10,1.500\n2.11,2.75');
  await reads('a comma that groups thousands before a decimal point', 'item;price;n\nA;1,250.00;1,5\nB;980.50;2,5', 'item,price,n\nA,"1,250.00","1,5"\nB,980.50,"2,5"');

  // ---- the rows on the page are the rows asked about: an inch mark opened a cell that took in every line to the next one
  const {parseCSV} = page();
  checks++; assert.deepStrictEqual(JSON.parse(JSON.stringify(parseCSV('item,n\nMonitor 24" LED,1\nCable,2\nMonitor 27" LED,3').rows)), [['Monitor 24" LED', '1'], ['Cable', '2'], ['Monitor 27" LED', '3']]);
  checks++; assert.deepStrictEqual(JSON.parse(JSON.stringify(parseCSV('item,n\n"a ""b"", c",1\n"two\nlines",2').rows)), [['a "b", c', '1'], ['two\nlines', '2']]);

  // ---- a file is sheets, or refused in words that follow its name
  const pdf = Buffer.concat([Buffer.from('%PDF-1.7\n'), Buffer.from(Array.from({length: 4000}, (_, at) => at * 7 % 256))]), NOT = 'it is not an Excel (.xlsx, .xls) or CSV file';
  await refuses('a PDF', 'scan.pdf', pdf, NOT);
  await refuses('a PDF named .csv', 'scan.csv', pdf, NOT);
  await refuses('a picture', 'photo.png', Buffer.from([0x89, 0x50, 0x4E, 0x47]), NOT);
  await refuses('a header alone', 'empty.csv', 'name,city\n', 'it has no rows under its header');
  const [sheet] = await reader().readFile(file('Sales 2024.tsv', 'city\tamount\nParis\t5'));
  checks++; assert.deepStrictEqual(JSON.parse(JSON.stringify(sheet)), {name: 'Sales 2024', data: 'city,amount\nParis,5', filename: 'Sales 2024.tsv', source: {kind: 'csv'}});

  // ---- text that a program wrote under a workbook's name (2026-12-29): lines are read as the same lines named .csv are
  const same = value => JSON.parse(JSON.stringify(value)), sheets = async (name, bytes, language) => same(await reader(language).readFile(file(name, bytes)));
  const rents = 'Unit,Tenant,Rent,Share,Due,Code\nA1,Müller,£85.00,20%,03/04/2026,0012\nA2,René,"£1,210.50",7.5%,15/04/2026,0013';
  const marked = mark => rents.split('\n').map(line => line.replace(/"([^"]*)"|,/g, (_, held) => held === undefined ? mark : held)).join('\n');
  for (const [what, bytes, language] of [
    ['commas, in UTF-8', rents], ['commas, in the code page of Western Europe', latin(rents)],
    ['tabs, as "Unicode Text"', Buffer.concat([Buffer.from([0xFF, 0xFE]), Buffer.from(marked('\t'), 'utf16le')])],
    ['semicolons', marked(';')], ['semicolons and decimal commas', latin('Name;Betrag\nMüller;1,50\nKöhler;1.202,75'), 'de-DE'],
    ['no line of names', '0012,85\n0013,155'],
  ]) {
    read.length = 0;
    const [named] = await sheets('rents.xls', bytes, language), [text] = await sheets('rents.csv', bytes, language);
    checks++; assert.deepStrictEqual({...named, filename: 'rents.csv'}, text, what); assert.deepStrictEqual([named.source, read], [{kind: 'csv'}, []], what);
  }
  checks++; assert.strictEqual((await sheets('rents.xls', rents))[0].data, rents, 'every cell as the file writes it');
  // A web page's cells are the texts it shows, in whatever code page and by whatever name its letters are written.
  const cells = tag => line => '<tr>' + line.map(cell => `<${tag}>${cell}</${tag}>`).join('') + '</tr>', [names, ...lines] = marked('\t').split('\n').map(line => line.split('\t'));
  const web = (body = lines, head = '', title = '') => `<html><head>${head}</head><body>${title}<table>${cells('th')(names)}${body.map(cells('td')).join('')}</table></body></html>`;
  const written = [lines[0].map(cell => cell.replace('ü', '&uuml;').replace('£', '&pound;')), lines[1].map(cell => cell.replace('é', '&#233;').replace('£', '&#xA3;'))];
  for (const [what, bytes] of [
    ['a page in UTF-8', web()], ['a page that says its code page', latin(web(lines, '<meta http-equiv="Content-Type" content="text/html; charset=windows-1252">'))],
    ['a page in the code page of Western Europe', latin(web())], ['letters by their names and numbers', web(written)],
    ['a page under an XML declaration', '<?xml version="1.0" encoding="utf-8"?>\n' + web()], ['a page under its title', web(lines, '<title>Rents</title>', '<h1>Rents of April</h1>')],
  ]) {
    const [sheet] = await sheets('rents.xls', bytes);
    checks++; assert.deepStrictEqual([sheet.data, sheet.source.kind, sheet.import.headerRow], [rents, 'excel', 1], what);
  }
  const markup = await sheets('t.xls', '<table><tr><td>Name</td><td>Note</td></tr><tr><td>AT&amp;T</td><td>a &#60; b &amp;euro;</td></tr></table>');
  checks++; assert.strictEqual(markup[0].data, 'Name,Note\nAT&T,a < b &euro;', "the marks of the page's own grammar stay its reader's");
  // Figures name no column, though a page's are texts: the first line of one without names is a line of data.
  const bare = lines.map(line => line.slice(2)), [unnamed] = await sheets('t.xls', `<table>${bare.map(cells('td')).join('')}</table>`);
  checks++; assert.deepStrictEqual([unnamed.data.split('\n').slice(0, 2), unnamed.import.headerRow], [['Column A,Column B,Column C,Column D', '£85.00,20%,03/04/2026,0012'], null]);
  const [years] = await sheets('t.xls', `<table>${[['Field', '1978', '1983', '1988'], ['Physics', '10', '12', '1,204'], ['Chemistry', '7', '9', '15']].map(cells('td')).join('')}</table>`);
  checks++; assert.strictEqual(years.data, 'Field,1978,1983,1988\nPhysics,10,12,"1,204"\nChemistry,7,9,15');
  // A workbook, and a spreadsheet's own text format, go to the workbook reader as they are.
  const book = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(book, XLSX.utils.aoa_to_sheet([['Unit', 'Rent'], ['A1', 85], ['<table>', 90]]), 'Rents');
  for (const bookType of ['xlsx', 'biff8', 'biff5', 'biff2', 'xlml', 'sylk', 'fods']) {
    const bytes = Buffer.from(XLSX.write(book, {type: 'buffer', bookType}));
    read.length = 0;
    const [sheet] = await sheets('rents.xls', bytes);
    checks++; assert(read.length === 1 && read[0].equals(bytes) && sheet.data === 'Unit,Rent\nA1,85\n<table>,90', bookType + ' ' + sheet.data);
  }

  // a name past what the services take is cut: the file was attached, and no question about it ran (2026-12-25)
  for (const name of ['r'.repeat(200) + '.csv', '\u{1F600}'.repeat(150) + '.csv', '売上'.repeat(80) + '.CSV']) {
    const [long] = await reader().readFile(file(name, 'a\n1'));
    checks++; assert(name.startsWith(long.name) && [...long.name].length === 128 && long.filename === name, long.name);
  }
  checks++; assert.strictEqual((await reader().readFile(file('r'.repeat(128) + '.csv', 'a\n1')))[0].name, 'r'.repeat(128));

  // ---- the bounds of a question, before it is asked
  const {readFile, overLimit} = reader(), sized = async (columns, rows) => (await readFile(file('a.csv',
    Array.from({length: columns}, (_, at) => 'c' + at).join(',') + '\n' + (Array(columns).fill(1).join(',') + '\n').repeat(rows))))[0];
  const spread = async blanks => (await readFile(file('a.csv', 'a,b\n1,2\n' + ',\n'.repeat(blanks) + '3,4\n' + ',\n'.repeat(5))))[0];
  for (const [what, sheets, reason] of [
    ['as wide as a sheet may be', [await sized(1000, 2)], ''],
    ['one column wider', [await sized(1001, 2)], 'a sheet may have at most 1,000 columns'],
    ['two sheets past the cells together', [await sized(100, 5000), await sized(100, 5001)], 'the sheets of a question may hold at most 1,000,000 cells together'],
    ['two sheets that hold as many', [await sized(100, 5000), await sized(100, 5000)], ''],
    // the blank lines between a sheet's lines are read with them, the ones after its last line are not (2026-12-25)
    ['blank lines up to the cells', [await spread(499998)], ''],
    ['one blank line more', [await spread(499999)], 'the sheets of a question may hold at most 1,000,000 cells together'],
    ['a worksheet\'s blank lines', [{name: 'w', data: 'a\n1', import: {columns: 1000, dataRows: 3, skippedBlankRows: Array(998).fill(4)}}], 'the sheets of a question may hold at most 1,000,000 cells together'],
    ['nine sheets', Array(9).fill(await sized(1, 1)), 'a question reads at most 8 sheets'],
    ['a worksheet, by what its import counted', [{name: 'w', data: 'a\n1', import: {columns: 1200, dataRows: 3}}], 'a sheet may have at most 1,000 columns'],
  ]) { checks++; assert.strictEqual(overLimit(sheets), reason, what); }

  console.log(`file reader: ${checks} checks passed`);
})().catch(error => { console.error(error); process.exit(1); });
