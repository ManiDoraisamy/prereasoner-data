const assert=require('node:assert/strict');
const path=require('node:path');
const {execFileSync}=require('node:child_process');
const XLSX=require('../public/vendor/xlsx-0.20.3.full.min.js');
require('../public/lib/number-format.js');
require('../public/lib/workbook-import.js');
const {readWorkbook}=require('../../tests/workbook_fixture.js');
const normalize=rows=>WORKBOOK_IMPORT.normalize(XLSX.utils.aoa_to_sheet(rows,{UTC:true}),XLSX);
assert.equal(normalize([['Report'],[],['id','amount'],[1,0],[2,10]]).import.headerRow,3);
assert.match(normalize([['id','amount'],[1,0]]).csv,/1,0/);
assert.equal(normalize([['id','id'],[1,2]]).csv,'id [column A],id [column B]\n1,2');
const summaries=normalize([['id','amount'],[1,2],['Total',2]]);
assert.equal(summaries.csv,'id,amount\n1,2');
assert.equal(summaries.summaryCsv,'id,amount\nTotal,2');
const missing=XLSX.utils.aoa_to_sheet([['id','amount'],[1,2]]);
missing.B2={t:'n',f:'1+1'};
assert.match(WORKBOOK_IMPORT.normalize(missing,XLSX).csv,/#UNAVAILABLE!/);
const blankFormula=XLSX.utils.aoa_to_sheet([['amount'],[1]]);blankFormula.A2={t:'n',f:'1+1'};
assert.match(WORKBOOK_IMPORT.normalize(blankFormula,XLSX).csv,/#UNAVAILABLE!/);
const timestamp=new Date('2026-06-01T13:45:00.000Z');
assert.match(normalize([['id','created'],[1,timestamp]]).csv,/2026-06-01T13:45:00/);
const merged=XLSX.utils.aoa_to_sheet([['id','amount'],[1,2],[null,3]]);
merged['!merges']=[{s:{r:1,c:0},e:{r:2,c:0}}];
assert.equal(WORKBOOK_IMPORT.normalize(merged,XLSX).csv,'id,amount\n1,2\n,3');
const grouped=XLSX.utils.aoa_to_sheet([['Order','Amounts',null],['ID','Net','Tax'],[1,10,2]]);
grouped['!merges']=[{s:{r:0,c:1},e:{r:0,c:2}}];
assert.match(WORKBOOK_IMPORT.normalize(grouped,XLSX).csv,/^"?Order ID"?,Amounts Net,Amounts Tax/);
const yearly=XLSX.utils.aoa_to_sheet([['State',2024,null,2023,null],['Name','Mines','Production','Mines','Production'],['Alabama',18,14382,20,12043]]);
yearly['!merges']=[{s:{r:0,c:1},e:{r:0,c:2}},{s:{r:0,c:3},e:{r:0,c:4}}];
assert.equal(WORKBOOK_IMPORT.normalize(yearly,XLSX).csv.split('\n')[0],'State Name,2024 Mines,2024 Production,2023 Mines,2023 Production');
const yearsHead=normalize([['Doctorates by field'],[],['Field',1978,1983,1988,1993],['Education',7194,7147,6362,6689],['Humanities',4231,3500,3558,4482]]);
assert.equal(yearsHead.import.headerRow,3);
assert.equal(yearsHead.csv.split('\n')[0],'Field,1978,1983,1988,1993');
assert.equal(yearsHead.csv.split('\n').length,3);
// A line of years with some years merged over a group of columns is a header (the IRS's excise taxes by fiscal year,
// 2026-12-02: "2006" over its rates, total and quarters). Counted cell by cell it held less than two thirds of the
// width, no header was found and every column was named by its letter.
const excise=XLSX.utils.aoa_to_sheet([['Federal excise taxes'],['Type',2004,2005,2006,null,null,null,2007,null,null,null,2008,2009,2010],
  [null,null,null,'Total','Q1','Q2','Q3','Total','Q1','Q2','Q3',null,null,null],['Gasoline',1,2,3,4,5,6,7,8,9,10,11,12,13]]);
excise['!merges']=[{s:{r:1,c:3},e:{r:1,c:6}},{s:{r:1,c:7},e:{r:1,c:10}}];
const exciseRead=WORKBOOK_IMPORT.normalize(excise,XLSX);
assert.equal(exciseRead.import.headerRow,2);
const exciseHead=exciseRead.csv.split('\n')[0].split(',');
assert.deepEqual(exciseHead.slice(0,5),['Type','2004','2005','2006','Column E']);
assert.deepEqual(exciseHead.slice(11),['2008','2009','2010']);
assert.equal(normalize([['Alabama',2020,1999,2005],['Alaska',1,2,3]]).import.headerRow,null);
assert.equal(normalize([['Region',5,6,7],['East',1,2,3]]).import.headerRow,null);
const tall=XLSX.utils.aoa_to_sheet([['State','Benefits',null,null,'Administration',null,null],[null,'Total','Federal','State','Total','Federal','State'],
  ['Alabama',8109,5977,2132,292,173,119],['Alaska',2715,2074,640,188,108,80]]);
tall['!merges']=[{s:{r:0,c:0},e:{r:1,c:0}},{s:{r:0,c:1},e:{r:0,c:3}},{s:{r:0,c:4},e:{r:0,c:6}}];
assert.equal(WORKBOOK_IMPORT.normalize(tall,XLSX).csv.split('\n')[0],
  'State,Benefits Total,Benefits Federal,Benefits State,Administration Total,Administration Federal,Administration State');
// A header on five lines (the Census Bureau's school finances, 2026-11-29): the first column's label merged down the
// header beside an empty column, a label over each group of columns with nothing merged, a blank line, names written
// down their columns. Read from its last line alone, three sources each held a column "Total 1". "General" over
// "formula" over "assistance", beside a column with nothing over it, names nothing: on the sheet it stands as "Red
// meat" stands over "Beef" beside "Veal", and nothing says whether it is a part of its column's name or a label over
// both columns; "Taxes and parent" over "government", beside a column with a line of its own above, is its column's.
const stacked=XLSX.utils.aoa_to_sheet([['Table 5.','Percentage distribution of revenue'],[],[],
  ['Geographic area',null,null,'Federal sources',null,'State sources',null,'Local sources',null],[],
  [null,null,null,null,null,null,'General',null,'Taxes and parent'],[null,null,null,null,null,null,'formula',null,'government'],
  [null,null,'Total','Total 1','Title I','Total 1','assistance','Total 1','contributions'],[],
  ['Alabama',null,100,17.3,2.5,51.9,38.7,30.8,14.6],['Alaska',null,100,20.6,2.5,57.9,43.6,21.5,19.5]]);
stacked['!merges']=[{s:{r:3,c:0},e:{r:7,c:1}}];
assert.equal(WORKBOOK_IMPORT.normalize(stacked,XLSX).csv.split('\n')[0],
  'Geographic area,,Total,Federal sources Total 1,Federal sources Title I,State sources Total 1,'
  +'State sources assistance,Local sources Total 1,Local sources Taxes and parent government contributions');
// A label merged over two lines of the header names its columns on both, once; a line of names under it joins after it.
const deep=XLSX.utils.aoa_to_sheet([['State','Total','Basis',null,null,null,'Status',null,null],[null,null,null,null,null,null,'All',null,'Limited'],
  [null,null,'Child','Adult','Disabled','Aged','Total','65+','Total'],['Alabama',13,6,2,2,1,3,2,1]]);
deep['!merges']=[{s:{r:0,c:0},e:{r:2,c:0}},{s:{r:0,c:1},e:{r:2,c:1}},{s:{r:0,c:2},e:{r:1,c:5}},{s:{r:0,c:6},e:{r:0,c:8}},{s:{r:1,c:6},e:{r:1,c:7}}];
assert.equal(WORKBOOK_IMPORT.normalize(deep,XLSX).csv.split('\n')[0],
  'State,Total,Basis Child,Basis Adult,Basis Disabled,Basis Aged,Status All Total,Status All 65+,Status Limited Total');
// A label directly over a name, beside columns nothing is written over, is a label over its group only where the sheet
// shows it: the names under it are the names under another label of its line (the Census Bureau's trade history:
// "Balance", "Exports", each over "Goods", "Services", "Total"). Where they are not (the USDA's meat availability: "Red
// meat" over "Beef", "Veal", "Pork"; "Poultry" over "Chicken", "Turkey") it names nothing, not even its own column:
// "Red meat Beef" beside a plain "Veal" would say what the sheet does not. A name over a blank header cell is its column's.
assert.equal(normalize([[null,'Balance',null,null,'Exports',null,null],['Period','Goods','Services','Total','Goods','Services','Total'],
  ['2024',1,2,3,4,5,6],['2025',2,3,5,5,6,11]]).csv.split('\n')[0],
  'Period,Balance Goods,Balance Services,Balance Total,Exports Goods,Exports Services,Exports Total');
assert.equal(normalize([['Year',null,'Red meat',null,null,'Poultry',null,'Fish'],[null,'Population','Beef','Veal','Pork','Chicken','Turkey',null],
  [2019,328,57.9,0.2,48.8,65.2,12.5,16.1],[2020,331,58.4,0.2,48.1,66.0,12.3,15.9]]).csv.split('\n')[0],
  'Year,Population,Beef,Veal,Pork,Chicken,Turkey,Fish');
// A title names nothing: its cells fill the first columns with no gap. Nor does one cell alone, or a line of figures.
assert.equal(normalize([['Sales report','Draft'],['Region','Amount','Units'],['East',1,2]]).csv.split('\n')[0],'Region,Amount,Units');
assert.equal(normalize([[null,null,'Updated in March'],['Region','Amount','Units'],['East',1,2]]).csv.split('\n')[0],'Region,Amount,Units');
assert.equal(normalize([['Totals',null,7,9],['Region','Area','Amount','Units'],['East','x',1,2]]).csv.split('\n')[0],'Region,Area,Amount,Units');
// Nor do a page's titles over a blank line, whatever stands beside them (the FAA's airmen by year: each printed
// page's titles and notes in its own columns of one sheet).
assert.equal(normalize([['TABLE 1',null,null,'TABLE 1'],['as of December 31',null,null,'Other'],[],['Category','2025','2024','2023'],['Pilots',1,2,3]])
  .csv.split('\n')[0],'Category,2025,2024,2023');
const blocks=normalize([['Year and area','Rate'],[],[1964,null],['Midwest',69.1],['South',64.4],[],[1965,null],['Midwest',68.1],['South',64.9],[],[]]);
assert.equal(blocks.csv,'Year and area,Rate\n,\n1964,\nMidwest,69.1\nSouth,64.4\n,\n1965,\nMidwest,68.1\nSouth,64.9');
assert.equal(blocks.import.dataRows,6);
assert.deepEqual(blocks.import.skippedBlankRows,[2,6]);
const fixtures=[['eval-formesign-assets-xls/assets.xls',3,4],['eval-neartail-supplier-report-xlsx/payments.xlsx',30,11],
  ['eval-formesign-procurement-xlsx/procurement.xlsx',1007,2]];
for(const [file,rows,header] of fixtures){
  const sheets=readWorkbook(path.join(__dirname,'../public/dataset',file));
  assert.equal(sheets[0].import.dataRows,rows);
  assert.equal(sheets[0].import.headerRow,header);
  assert(!sheets[0].csv.includes('Last reviewed:'));
}
assert(readWorkbook(path.join(__dirname,'../public/dataset/eval-formesign-assets-xls/assets.xls'))[0].csv.includes('2012-02-06'));
const fixture=path.resolve(__dirname,'../public/dataset/eval-formesign-assets-xls/assets.xls');
const worker=path.resolve(__dirname,'../../tests/workbook_fixture.js');
const original=readWorkbook(fixture)[0].csv;
for(const zone of ['UTC','America/Los_Angeles','Pacific/Auckland']){
  const csv=execFileSync(process.execPath,['-e',`process.stdout.write(require(${JSON.stringify(worker)}).readWorkbook(${JSON.stringify(fixture)})[0].csv)`],
    {encoding:'utf8',env:{...process.env,TZ:zone}});
  assert.equal(csv,original,'worksheet dates changed in '+zone);
}
// An elapsed duration ([h]:mm) is the time the sheet shows, its hours past a day and all, with its seconds where the
// format shows them or the time has some; its day count (1.1458 for 27:30) said nothing of a time, and before that it
// was a timestamp near 1900. Dates and [Red] amounts read as before, in both systems.
const os=require('node:os'),fs=require('node:fs');
for(const date1904 of [false,true]){
  const ws=XLSX.utils.aoa_to_sheet([['worked','day','amount']]);
  const put=(r,c,v,z)=>{ws[XLSX.utils.encode_cell({r,c})]={t:'n',v,z};};
  put(1,0,55/48,'[h]:mm');put(1,1,45292,'yyyy-mm-dd');put(1,2,-1234.5,'#,##0.00;[Red]-#,##0.00');
  put(2,0,0.75,'[mm]:ss');put(2,1,45293,'yyyy-mm-dd');put(2,2,20,'#,##0.00;[Red]-#,##0.00');
  put(3,0,29130/86400,'[h]:mm');put(3,1,45294,'yyyy-mm-dd');put(3,2,0,'0');
  put(4,0,65,'[h]:mm:ss');put(4,1,45295,'yyyy-mm-dd');put(4,2,0,'0');
  ws['!ref']='A1:C5';
  const book=XLSX.utils.book_new();XLSX.utils.book_append_sheet(book,ws,'Hours');
  if(date1904)book.Workbook={WBProps:{date1904:true}};
  const file=path.join(os.tmpdir(),`elapsed-${date1904?1904:1900}-${process.pid}.xlsx`);
  fs.writeFileSync(file,Buffer.from(XLSX.write(book,{type:'array',bookType:'xlsx'})));
  try{
    const [worked,second,exact,long]=readWorkbook(file)[0].csv.trim().split('\n').slice(1).map(line=>line.split(','));
    assert.deepEqual([worked[0],second[0],exact[0],long[0]],['27:30','18:00:00','8:05:30','1560:00:00']);
    assert.equal(worked[1],date1904?'2028-01-02':'2024-01-01');
    assert.equal(worked[2],'-1234.5');
  }finally{fs.unlinkSync(file);}
}
// Live hosts (the Excel task pane, the Sheets sidebar) post cell grids to the same worker. A grid
// must import exactly like an upload of the same cells, and fail the same way.
const {normalizeGrids}=require('../../tests/workbook_fixture.js');
const cells=[['worked','day','amount','paid'],[55/48,45292,-1234.5,true],[0.75,45293,20,false]];
const cellFormats=[[],['[h]:mm','yyyy-mm-dd','#,##0.00;[Red]-#,##0.00','General'],
  ['[mm]:ss','yyyy-mm-dd','#,##0.00;[Red]-#,##0.00','General']];
for(const date1904 of [false,true]){
  const ws=XLSX.utils.aoa_to_sheet(cells);
  cellFormats.forEach((row,r)=>row.forEach((z,c)=>{if(z&&z!=='General')ws[XLSX.utils.encode_cell({r,c})].z=z;}));
  const book=XLSX.utils.book_new();XLSX.utils.book_append_sheet(book,ws,'Hours');
  if(date1904)book.Workbook={WBProps:{date1904:true}};
  const file=path.join(os.tmpdir(),`grid-${date1904?1904:1900}-${process.pid}.xlsx`);
  fs.writeFileSync(file,Buffer.from(XLSX.write(book,{type:'array',bookType:'xlsx'})));
  try{
    const uploaded=readWorkbook(file)[0];
    const [grid]=normalizeGrids([{name:'Hours',rows:cells,formats:cellFormats,date1904}]);
    assert.equal(grid.csv,uploaded.csv,'a host grid imports exactly like an upload of the same cells');
    assert.equal(JSON.stringify(grid.import),JSON.stringify(uploaded.import));   // results from separate VM realms
  }finally{fs.unlinkSync(file);}
}
// Messy headers preserve every value and its source position. Suspected shifts
// use neutral names rather than guessing a binding that could yield wrong money.
const shifted=[['order ID','customer','city','tier','ordered','currency','amount'],
  [1,101,'Sherlock Holmes','London','Gold','Magnifying Glass','GBP',118],
  [2,102,'Sherlock Holmes','London','Gold','Calabash Pipe','GBP',95]];
const [shiftedSheet]=normalizeGrids([{name:'sales',rows:shifted}]);
assert.match(shiftedSheet.csv,/Column A,Column B,Column C,Column D,Column E,Column F,Column G,Column H/);
assert.match(shiftedSheet.csv,/1,101,Sherlock Holmes,London,Gold,Magnifying Glass,GBP,118/);
assert.match(shiftedSheet.import.warnings.join(' '),/shifted/);
const [realigned]=normalizeGrids([{name:'sales',rows:[[null,...shifted[0]],...shifted.slice(1)]}]);
assert.match(realigned.csv,/Column A,order ID,customer,city,tier,ordered,currency,amount/);
assert.deepEqual(Array.from(realigned.import.leftOutColumns),[]);
const [helper]=normalizeGrids([{name:'orders',rows:[['id','amount',null],[1,10,'check'],[2,20,'ok']]}]);
assert.equal(helper.csv,'id,amount,Column C\n1,10,check\n2,20,ok');
const [numbers]=normalizeGrids([{name:'numbers',rows:[[1,2],[3,4]]}]);
assert.equal(numbers.csv,'Column A,Column B\n1,2\n3,4');
assert.equal(numbers.import.headerRow,null);
// A blank column between two tables side by side reaches the engine as the gap it is (the Census Bureau's
// state-to-state flows beside its movers by state, 2026-12-01): its header cell goes out empty, so the sheet
// compiler cuts the tables there, and the column map binds it by the name the engine gives an empty header cell,
// its place in the CSV (engine/column_names.py canonical_columns), so the map matches the CSV's own columns. A column
// the header leaves unnamed but a line fills keeps its letter in the CSV; past column A the engine's name and the
// sheet's letter differ, and a clash between them is shortened with each one's place, as the engine does
// (tests/test_request_limits.py pins the same CSV and map on the engine's side).
const beside=WORKBOOK_IMPORT.normalize(XLSX.utils.aoa_to_sheet([['From','To','Estimate',null,'State','In-movers'],
  ['Ohio','Iowa',12,null,'Ohio',40],['Iowa','Ohio',7,null,'Iowa',33]]),XLSX);
assert.equal(beside.csv,'From,To,Estimate,,State,In-movers\nOhio,Iowa,12,,Ohio,40\nIowa,Ohio,7,,Iowa,33');
assert.deepEqual(beside.import.columnBindings.map(b=>[b.name,b.column]),
  [['From','A'],['To','B'],['Estimate','C'],['Column D','D'],['State','E'],['In-movers','F']]);
const offsetSheet=XLSX.utils.aoa_to_sheet([['State','Amount',null,null,'Region','Total'],['CA',1,9,null,'West',5],['NY',2,8,null,'East',7]],{origin:'B1'});
offsetSheet['!ref']='B1:G3';
const offset=WORKBOOK_IMPORT.normalize(offsetSheet,XLSX);
assert.equal(offset.csv.split('\n')[0],'State,Amount,Column D,,Region,Total');
assert.deepEqual(offset.import.columnBindings.map(b=>[b.name,b.column]),
  [['State','B'],['Amount','C'],['Column D [column C]','D'],['Column D [column D]','E'],['Region','F'],['Total','G']]);
const [dupes]=normalizeGrids([{name:'dupes',rows:[['id','customer','customer'],[1,'A','B']]}]);
assert.equal(dupes.csv,'id,customer [column B],customer [column C]\n1,A,B');
const [errors]=normalizeGrids([{name:'errors',rows:[['id','ratio'],[1,'#DIV/0!']],errors:[[false,false],[false,true]]}]);
assert.match(errors.csv,/#DIV\/0!/);
assert.match(errors.import.warnings.join(' '),/not numbers/);
const sections=normalizeGrids([{name:'sales',rows:[['item','amount'],['A',2],['B',3],['Total',5]]}]);
assert.equal(sections.length,2);
assert.equal(sections[0].csv,'item,amount\nA,2\nB,3');
assert.equal(sections[1].csv,'item,amount\nTotal,5');
assert.equal(sections[1].name,'sales summaries');
// A row led by a total label is a summary even when it carries attributes: a regional subtotal or a
// total that names its currency was counted twice as data (2026-10-04).
const regional=normalize([['item','region','amount'],['A','FR',2],['Total','FR',3]]);
assert.equal(regional.csv,'item,region,amount\nA,FR,2');
assert.equal(regional.summaryCsv,'item,region,amount\nTotal,FR,3');
// A total label beside names alone sums nothing. The IRS's collections by state name a group's columns on the header's
// second line, "Total" first: lifted out as a total row, it left every column its letter for a name, and "Railroad
// retirement tax" was served as "Column H" (2026-12-25). A total heading over lines of its own is no total row either.
const taxes=normalizeGrids([{name:'taxes',rows:[['State','All taxes','Individual income tax',null,null],
  [null,null,'Total','Withheld by employers [3]','Railroad retirement tax'],['Alabama',10,8,5,3],['Alaska',4,3,2,1]]}]);
assert.equal(taxes.length,1);
assert.equal(taxes[0].csv.split('\n')[2],',,Total,Withheld by employers [3],Railroad retirement tax');
const headed=normalizeGrids([{name:'headed',rows:[['age','people'],['Men',null],['under 65',3],['Total',null],['under 65',7],['over 65',4]]}]);
assert.equal(headed.length,1);
assert.equal(headed[0].csv,'age,people\nMen,\nunder 65,3\nTotal,\nunder 65,7\nover 65,4');
// Its near neighbour, a total whose figures are written as text, is still one.
const written=normalizeGrids([{name:'written',rows:[['item','region','amount'],['A','FR','$1,000'],['B','FR','$234'],['Total','FR','$1,234']]}]);
assert.equal(written.length,2);
assert.equal(written[0].csv,'item,region,amount\nA,FR,"$1,000"\nB,FR,$234');
assert.equal(written[1].csv,'item,region,amount\nTotal,FR,"$1,234"');
// Exact source rows survive skipped blanks and separated totals. Compact runs
// identify physical observations, including duplicate-looking source rows.
const [lineageData,lineageTotals]=normalizeGrids([{name:'Ledger',rows:[['item','amount'],['A',2],[],['A',2],['Total',4]]}]);
assert.deepEqual(JSON.parse(JSON.stringify(lineageData.import.sourceRows)),
  {encoding:'ranges',count:2,ranges:[[0,2,1],[1,4,1]]});
assert.deepEqual(JSON.parse(JSON.stringify(lineageTotals.import.sourceRows)),
  {encoding:'ranges',count:1,ranges:[[0,5,1]]});
assert.equal(lineageData.import.sourceSheet,'Ledger');
assert.equal(lineageTotals.import.sourceSheet,'Ledger');
assert.equal(lineageTotals.import.dataRows,1);
const [contiguous]=normalizeGrids([{name:'Run',rows:[['id','amount'],[1,2],[2,3],[3,4]]}]);
assert.deepEqual(JSON.parse(JSON.stringify(contiguous.import.sourceRows)),
  {encoding:'ranges',count:3,ranges:[[0,2,3]]});
// Embedded newlines in a summary cell are not extra observations.
const [notesData,notesTotal]=normalizeGrids([{name:'Notes',rows:[['item','note','amount'],['A','ok',2],['Total','first\nsecond',2]]}]);
assert.equal(notesData.import.dataRows,1);
assert.equal(notesTotal.import.dataRows,1);
assert.deepEqual(JSON.parse(JSON.stringify(notesTotal.import.sourceRows)),
  {encoding:'ranges',count:1,ranges:[[0,3,1]]});
assert.equal(normalize([['region','amount','currency'],['FR',100,'USD'],['DE',50,'USD'],['Total',150,'USD']]).csv,
  'region,amount,currency\nFR,100,USD\nDE,50,USD');
// Summaries give way before a workbook is refused: five tabs with a total row each were ten tables,
// over the limit of eight, with no picker in the Sheets sidebar (2026-10-04).
require('../public/lib/upload-limits.js');
const totalled=name=>({name,rows:[['item','amount'],['A',2],['B',3],['Total',5]]});
const five=WORKBOOK_IMPORT.convert({grids:['N','S','E','W','C'].map(totalled)},XLSX,UPLOAD_LIMITS);
assert.equal(five.ok,true,five.error);
assert.deepEqual(five.sheets.map(sheet=>sheet.name),['N','N summaries','S','S summaries','E','E summaries','W','C']);
assert.match(five.sheets[6].import.warnings.join(' '),/left out to avoid counting them twice/);
assert.match(five.sheets[0].import.warnings.join(' '),/separated into a summaries table/);
const eight=WORKBOOK_IMPORT.convert({grids:'ABCDEFGH'.split('').map(totalled)},XLSX,UPLOAD_LIMITS);
assert.equal(eight.ok,true,eight.error);
assert.deepEqual(eight.sheets.map(sheet=>sheet.name),'ABCDEFGH'.split(''));
const two=WORKBOOK_IMPORT.convert({grids:['N','S'].map(totalled)},XLSX,UPLOAD_LIMITS);
assert.deepEqual(two.sheets.map(sheet=>sheet.name),['N','N summaries','S','S summaries']);
const [groupedGrid]=normalizeGrids([{name:'grouped',rows:[['Order','Amounts',null],['ID','Net','Tax'],[1,10,2]],
  merges:[{s:{r:0,c:1},e:{r:0,c:2}}]}]);
assert.match(groupedGrid.csv,/"?ID"?,Amounts Net,Amounts Tax/);
// The server CSV parser and the browser importer use the same positional
// naming contract, including UTF-8 PostgreSQL's 63-byte identifier bound.
const headers=['amount','amount','', '東京'.repeat(40), 'x'.repeat(52)+' [column C]', 'x'.repeat(100),
  // A Forms grid's items differ only at the end, past 63 bytes (2026-10-04).
  'How satisfied are you with the following aspects of our service? [Speed]',
  'How satisfied are you with the following aspects of our service? [Support]'];
const imported=normalize([headers,[1,2,3,4,5,6]]);
const expected=JSON.parse(execFileSync('python',['-c',
  'import json,sys; from engine.column_names import canonical_columns; print(json.dumps(canonical_columns(json.loads(sys.stdin.buffer.read().decode("utf-8")))))'],
  {input:JSON.stringify(headers),encoding:'utf8'}));
assert.deepEqual(imported.import.columnBindings.map(binding=>binding.name),expected);
assert(expected.every(name=>Buffer.byteLength(name,'utf8')<=63));
// A workbook whose bytes are CSV text keeps each number's text, for the engine's one parser to read:
// SheetJS dropped every comma, so "1,50" came through as 150 and "1.234,56" as 1.23456 (release
// review, 2026-10-07). A number a real workbook formats with grouping still arrives as its value (above).
const csvText=WORKBOOK_IMPORT.convert({buffer:Buffer.from('id,amount\n1,"1,50"\n2,"1.234,56"\n3,"1,234.56"\n4,"12,34,567"\n5,-5\n')},
  XLSX,UPLOAD_LIMITS);
assert.equal(csvText.ok,true,csvText.error);
assert.equal(csvText.sheets[0].csv,'id,amount\n1,"1,50"\n2,"1.234,56"\n3,"1,234.56"\n4,"12,34,567"\n5,-5');
// A percentage cell is the percent the sheet shows (0.2 under 0% is 20%), through a file and a host grid
// alike: the stored fraction went in, and a "tax percent" column applied 20% as 0.2% (release review,
// revision 2, 2026-10-07). The same fraction without a percentage format stays the fraction.
const rates=[['item','tax_percent','discount'],['A',0.2,0.2],['B',0.075,-0.05],['C',-0.05,0.333]];
const rateFormats=[[],['General','0%','General'],['General','0.0%','General'],['General','0%','General']];
const rateSheet=XLSX.utils.aoa_to_sheet(rates);
rateFormats.forEach((row,r)=>row.forEach((z,c)=>{if(z!=='General')rateSheet[XLSX.utils.encode_cell({r,c})].z=z;}));
const rateBook=XLSX.utils.book_new();XLSX.utils.book_append_sheet(rateBook,rateSheet,'Rates');
const rateFile=WORKBOOK_IMPORT.convert({buffer:Buffer.from(XLSX.write(rateBook,{type:'array',bookType:'xlsx'}))},XLSX,UPLOAD_LIMITS);
assert.equal(rateFile.ok,true,rateFile.error);
assert.equal(rateFile.sheets[0].csv,'item,tax_percent,discount\nA,20%,0.2\nB,7.5%,-0.05\nC,-5%,0.333');
const [rateGrid]=normalizeGrids([{name:'Rates',rows:rates,formats:rateFormats}]);
assert.equal(rateGrid.csv,rateFile.sheets[0].csv,'a host grid reads percentages like a file');
// A number goes out whole, in plain digits, through a file and a host grid alike: the CSV gave it as Excel's General
// format shows it in a narrow cell (2209131137.42 as 2209131137, thirteen digits as 1.23457E+12, a third as
// 0.333333333), so lines no longer added up to their total and a long code kept six of its digits (2026-12-04).
// It goes out at Excel's fifteen significant digits, which drop the binary error a file stores (39459.99999999999
// is 39460, 0.1+0.2 is 0.3), a whole number whole; never an exponent, and at most the twenty decimal places the
// engine's numbers keep.
const long=[['tax','collected','code','rate'],['Sales',2209131137.42,1234567890123,0.000012345678912],['Fuel',254109004.13,98765432109876,1/3],
  ['Big',1e21,-1.5e22,1e-7],['Small',1.2345678901234567e-7,-1e-25,0.1+0.2],['Plain',-12.5,0,2024],
  ['Stored',39459.99999999999,1234567890123456,450.78603999999996]];
const longCsv='tax,collected,code,rate\nSales,2209131137.42,1234567890123,0.000012345678912\nFuel,254109004.13,98765432109876,0.333333333333333\n'
  +'Big,1000000000000000000000,-15000000000000000000000,0.0000001\nSmall,0.00000012345678901235,0,0.3\nPlain,-12.5,0,2024\n'
  +'Stored,39460,1234567890123456,450.78604';
assert.equal(normalize(long).csv,longCsv);
const longBook=XLSX.utils.book_new();XLSX.utils.book_append_sheet(longBook,XLSX.utils.aoa_to_sheet(long),'Taxes');
const longFile=WORKBOOK_IMPORT.convert({buffer:Buffer.from(XLSX.write(longBook,{type:'array',bookType:'xlsx'}))},XLSX,UPLOAD_LIMITS);
assert.equal(longFile.ok,true,longFile.error);
assert.equal(longFile.sheets[0].csv,longCsv,'a file gives its numbers whole');
assert.equal(normalizeGrids([{name:'Taxes',rows:long}])[0].csv,longCsv,'a host grid gives its numbers whole');
assert.equal(normalize([['id','amount'],[1,2209131137.42],[2,0.5],['Total',2209131137.92]]).summaryCsv,'id,amount\nTotal,2209131137.92');
// One tab past the limits refuses the workbook, unless the caller has no picker to choose again from: the Sheets sidebar
// names it and goes on with the others. A table's characters have no limit of their own (2026-12-16): the request's
// bound them.
{
  const small={name:'Small',rows:[['a','b'],[1,2]]},big={name:'Big',rows:[['note'],['x'.repeat(200)]]};
  const limits={sheets:8,columns:256,cells:1000000,totalChars:150};
  assert.equal(WORKBOOK_IMPORT.convert({grids:[big]},XLSX,{...limits,totalChars:250}).ok,true,'a table as large as the request');
  const refused=WORKBOOK_IMPORT.convert({grids:[small,big]},XLSX,limits);
  assert.equal(refused.ok,false);
  assert.equal(refused.error,'the expanded workbook is too large');
  const kept=WORKBOOK_IMPORT.convert({grids:[small,big],leaveOut:true},XLSX,limits);
  assert.deepEqual(kept.sheets.map(sheet=>sheet.name),['Small']);
  assert.deepEqual(kept.leftOut,[{name:'Big',reason:'the expanded workbook is too large'}]);
  const whole={name:'Whole',rows:[['note'],['y'.repeat(80)]]},more={name:'More',rows:[['note'],['z'.repeat(80)]]};
  assert.equal(WORKBOOK_IMPORT.convert({grids:[whole,more]},XLSX,limits).error,'the expanded workbook is too large');
  const spared=WORKBOOK_IMPORT.convert({grids:[whole,more],leaveOut:true},XLSX,limits);
  assert.deepEqual(spared.sheets.map(sheet=>sheet.name),['Whole']);
  assert.deepEqual(spared.leftOut,[{name:'More',reason:'the expanded workbook is too large'}]);
}
// A worksheet's limits read the cells it holds, not the range it declares: a sheet formatted down a whole column
// declares 1,048,576 rows and one formatted across 16,384 columns, and a 49 KB workbook of 401 rows was refused as
// "more than 50,000 data rows" on the deployed site (2026-11-30). A sheet that does hold more is still refused. A
// sheet's rows are bounded by the cells alone (2026-12-16): fresh dev's Seattle bicycle counter (122,675 rows of 4,
// 490,700 cells) was refused as "more than 50,000 data rows".
{
  const file=(sheet,limits=UPLOAD_LIMITS)=>{
    const book=XLSX.utils.book_new();XLSX.utils.book_append_sheet(book,sheet,'Counts');
    return WORKBOOK_IMPORT.convert({buffer:Buffer.from(XLSX.write(book,{type:'array',bookType:'xlsx'}))},XLSX,limits);
  };
  const styledDown=XLSX.utils.aoa_to_sheet([['county','sites'],['Albany',12],['Bronx',7]]);
  styledDown['!ref']='A1:W1048576';
  const down=file(styledDown);
  assert.equal(down.ok,true,down.error);
  assert.equal(down.sheets[0].csv,'county,sites\nAlbany,12\nBronx,7');
  assert.equal(down.sheets[0].import.sourceRange,'A1:B3');
  const styledAcross=XLSX.utils.aoa_to_sheet([['county','sites'],['Albany',12]]);
  styledAcross['!ref']='A1:XFD2';
  const across=file(styledAcross);
  assert.equal(across.ok,true,across.error);
  assert.equal(across.sheets[0].csv,'county,sites\nAlbany,12');
  assert.equal(UPLOAD_LIMITS.rows,undefined,'a sheet\'s rows have no limit of their own');
  const long=file(XLSX.utils.aoa_to_sheet([['n','count'],...Array.from({length:122675},(_,i)=>[i,1])]));
  assert.equal(long.ok,true,long.error);
  assert.equal(long.sheets[0].import.dataRows,122675);
  const past=file(XLSX.utils.aoa_to_sheet([['n'],...Array.from({length:1001},(_,i)=>[i])]),{...UPLOAD_LIMITS,cells:1000});
  assert.equal(past.error,'Sheet "Counts": each worksheet may contain at most 1,000 cells');
  const wide=file(XLSX.utils.aoa_to_sheet([Array.from({length:UPLOAD_LIMITS.columns+1},(_,i)=>'c'+i),Array.from({length:UPLOAD_LIMITS.columns+1},(_,i)=>i)]));
  assert.equal(wide.error,'Sheet "Counts": each worksheet may contain at most 1,000 columns');
  const full=file(XLSX.utils.aoa_to_sheet([['n'],...Array.from({length:1000},(_,i)=>[i])]),{...UPLOAD_LIMITS,cells:1000});
  assert.equal(full.ok,true,full.error);
  assert.equal(full.sheets[0].import.dataRows,1000);
  // Refused or read whole, never short (the eighth outside review, 2026-12-16): a reader stopped at a row count kept the
  // lines above a blank row at the stop and said nothing, so a total came back short. At the row limit there was (the
  // reader stopped at 50,002 rows) the same sheets are now read whole; past the cells they are refused.
  const lines=(sheet,limits)=>{const out=file(sheet,limits);return out.ok?out.sheets[0].csv.split('\n'):out.error;};
  const ledger=(total,blankAt)=>XLSX.utils.aoa_to_sheet([['Name','Value'],...Array.from({length:total},(_,i)=>i+2===blankAt?[]:['r'+(i+1),i+1])]);
  const separated=lines(ledger(60000,50002));
  assert.equal(separated[separated.length-1],'r60000,60000','60,000 rows with row 50,002 blank, read whole');
  assert.equal(separated.length,60001);
  const blocks=XLSX.utils.aoa_to_sheet([['Name','Value'],...Array.from({length:10},(_,i)=>['a'+i,10])]);
  XLSX.utils.sheet_add_aoa(blocks,Array.from({length:90},(_,i)=>['b'+i,90]),{origin:'A50003'});
  const both=lines(blocks);
  assert.deepEqual([both.length,both[1],both[both.length-1]],[50092,'a0,10','b89,90'],'10 rows, a gap, 90 from row 50,003: both blocks');
  // The same two shapes at a cell limit: the first row past the limit's lines blank, the rows under it still filled.
  const small={...UPLOAD_LIMITS,cells:1000};
  assert.equal(lines(ledger(1200,1002),{...small,columns:1000}).toString(),'Sheet "Counts": each worksheet may contain at most 1,000 cells');
  const gapped=XLSX.utils.aoa_to_sheet([['Name'],...Array.from({length:10},(_,i)=>['a'+i])]);
  XLSX.utils.sheet_add_aoa(gapped,Array.from({length:90},(_,i)=>['b'+i]),{origin:'A1003'});
  assert.equal(lines(gapped,small).toString(),'Sheet "Counts": it holds a value at row 1,003, far below its other lines (the last at row 11): '+
    'with the empty rows between, it holds more than 1,000 cells; move or delete what stands below row 11');
  // A small sheet with one value typed far below its lines is told where that value is, not that it is too large; a sheet
  // whose lines themselves pass the cells keeps the limit's words (the Accuracy review, 2026-12-16).
  // The sheets here are as wide as takes the grid's last row past the cells (two columns while they are 1,000,000), so the
  // limit moves in its one definition (lib/upload-limits.js).
  const most=UPLOAD_LIMITS.cells.toLocaleString('en-US');
  const filler=Array.from({length:Math.max(0,Math.floor(UPLOAD_LIMITS.cells/1048576)-1)},(_,i)=>'More '+(i+1));
  const stray=XLSX.utils.aoa_to_sheet([['Name','Value',...filler],...Array.from({length:5000},(_,i)=>['r'+i,i,...filler.map(()=>i)])]);
  XLSX.utils.sheet_add_aoa(stray,[['x']],{origin:'A1048576'});
  assert.equal(file(stray).error,'Sheet "Counts": it holds a value at row 1,048,576, far below its other lines (the last at row 5,001): '+
    'with the empty rows between, it holds more than '+most+' cells; move or delete what stands below row 5,001');
  assert.equal(lines(ledger(1200,null),small).toString(),'Sheet "Counts": each worksheet may contain at most 1,000 cells');
  // Lines that fit with one empty row among them that takes the sheet past the cells: nothing stands far below them, so
  // the empty row is counted (the Accuracy review's case 9: 2,500 lines of two with row 1,000 blank under 5,000 cells).
  const inner=XLSX.utils.aoa_to_sheet([['a','b'],...Array.from({length:2501},(_,i)=>i===998?[]:[i,i])]);
  assert.equal(file(inner,{...UPLOAD_LIMITS,cells:5000}).error,
    'Sheet "Counts": each worksheet may contain at most 5,000 cells, and with its 1 empty row this one holds more');
  // Two values far below the lines: the first named, and the row the lines end at clears both.
  const wider=Array.from({length:Math.max(0,Math.floor(UPLOAD_LIMITS.cells/700000)-1)},(_,i)=>'More '+(i+1));     // row 700,000 past the cells too
  const twice=XLSX.utils.aoa_to_sheet([['Name','Value',...wider],...Array.from({length:5000},(_,i)=>['r'+i,i,...wider.map(()=>i)])]);
  XLSX.utils.sheet_add_aoa(twice,[['x']],{origin:'A700000'});XLSX.utils.sheet_add_aoa(twice,[['y']],{origin:'A1048576'});
  assert.equal(file(twice).error,'Sheet "Counts": it holds a value at row 700,000, far below its other lines (the last at row 5,001): '+
    'with the empty rows between, it holds more than '+most+' cells; move or delete what stands below row 5,001');
  // A range that ends at the grid's last row by formatting alone (a styled cell with no value) still opens, read whole.
  const tail=XLSX.utils.aoa_to_sheet([['county','sites'],['Albany',12],['Bronx',7]]);
  tail.A1048576={t:'z'};tail['!ref']='A1:B1048576';
  const styled=file(tail);
  assert.equal(styled.ok,true,styled.error);
  assert.equal(styled.sheets[0].csv,'county,sites\nAlbany,12\nBronx,7');
  // One definition of a cell: a sheet's data lines by its columns, its header line not counted, the engine's. 250,000
  // rows of four under a header fill the limit exactly; one row more is past it; two tabs share the workbook's cells.
  const exact=file(XLSX.utils.aoa_to_sheet([['a','b','c','d'],...Array.from({length:2500},(_,i)=>[i,i,i,i])]),{...UPLOAD_LIMITS,cells:10000});
  assert.equal(exact.ok,true,exact.error);
  const over=file(XLSX.utils.aoa_to_sheet([['a','b','c','d'],...Array.from({length:2501},(_,i)=>[i,i,i,i])]),{...UPLOAD_LIMITS,cells:10000});
  assert.equal(over.error,'Sheet "Counts": each worksheet may contain at most 10,000 cells');
  const tab=name=>({name,rows:[['n'],...Array.from({length:600},(_,i)=>[i])]});
  assert.equal(WORKBOOK_IMPORT.convert({grids:[tab('One'),tab('Two')]},XLSX,{...UPLOAD_LIMITS,cells:1000}).error,'the workbook has more than 1,000 cells');
  const shared=WORKBOOK_IMPORT.convert({grids:[tab('One'),tab('Two')],leaveOut:true},XLSX,{...UPLOAD_LIMITS,cells:1000});
  assert.deepEqual([shared.sheets.map(sheet=>sheet.name),shared.leftOut],[['One'],[{name:'Two',reason:'the workbook has more than 1,000 cells'}]]);
}
// A cell of text under a date format is the text it holds. The reader hands it over as a date that is none, and the
// importer threw "Invalid time value" on it: the whole upload of five real government workbooks failed (a header
// "Oct.3" in a column formatted d-mmm, "Total Population 1/1/2025" formatted m/d/yy; 2026-11-30).
{
  const dated=XLSX.utils.aoa_to_sheet([['Kind of business','Oct.3'],['Retail',1],['Food',2]]);
  dated.B1.z='d-mmm';
  assert.equal(WORKBOOK_IMPORT.normalize(dated,XLSX).csv,'Kind of business,Oct.3\nRetail,1\nFood,2');
  const book=XLSX.utils.book_new();XLSX.utils.book_append_sheet(book,dated,'Table 1.');
  const read=WORKBOOK_IMPORT.convert({buffer:Buffer.from(XLSX.write(book,{type:'array',bookType:'xlsx'}))},XLSX,UPLOAD_LIMITS);
  assert.equal(read.ok,true,read.error);
  assert.equal(read.sheets[0].csv,'Kind of business,Oct.3\nRetail,1\nFood,2');
}
// A question reads eight worksheets. A workbook that holds more is read by its first eight, in its own order, and
// the others that hold cells are named as left out; an empty worksheet is not named. Refused whole ("workbooks may
// contain at most 8 worksheets"), 18 of 95 real government workbooks could not be asked through a file upload.
{
  const book=XLSX.utils.book_new();
  for(let at=1;at<=11;at++)XLSX.utils.book_append_sheet(book,at===10?XLSX.utils.aoa_to_sheet([[]]):XLSX.utils.aoa_to_sheet([['id','n'],[at,at*2]]),'T'+at);
  const many=WORKBOOK_IMPORT.convert({buffer:Buffer.from(XLSX.write(book,{type:'array',bookType:'xlsx'}))},XLSX,UPLOAD_LIMITS);
  assert.equal(many.ok,true,many.error);
  assert.deepEqual(many.sheets.map(sheet=>sheet.name),['T1','T2','T3','T4','T5','T6','T7','T8']);
  assert.deepEqual(many.leftOut,[{name:'T9',reason:'a question reads 8 worksheets'},{name:'T11',reason:'a question reads 8 worksheets'}]);
  assert.equal(many.sheets[7].csv,'id,n\n8,16');
}
// The lines over a header that name no column go with the table in its import record: its name, period and unit
// ("Fiscal Years 2020 to 2024 ($000)" over the Washington DOR's collections, fresh dev, 2026-12-02), nearest first,
// each by how far over the CSV's header line it stands, the name lines over the header (part of its columns' names)
// not counted. A line of more cells than a title holds ends them; a header on the first line has none.
{
  const [titled]=normalizeGrids([{name:'Table 2',rows:[['Table 2'],['NET WASHINGTON STATE TAX COLLECTIONS:'],[],
    ['Fiscal Years 2020 to 2024 ($000)'],['Source','Fiscal Year 2020','Fiscal Year 2021'],['Sales',15039,16399]]}]);
  assert.deepEqual(JSON.parse(JSON.stringify(titled.import.titles)),[[1,[['A','Fiscal Years 2020 to 2024 ($000)']]],
    [3,[['A','NET WASHINGTON STATE TAX COLLECTIONS:']]],[4,[['A','Table 2']]]]);
  assert.equal(titled.csv.split('\n')[0],'Source,Fiscal Year 2020,Fiscal Year 2021');
  const [grouped]=normalizeGrids([{name:'grouped',rows:[['Orders by quarter (USD)'],['Order','Amounts',null],['ID','Net','Tax'],[1,10,2]],
    merges:[{s:{r:1,c:1},e:{r:1,c:2}}]}]);
  assert.match(grouped.csv,/"?ID"?,Amounts Net,Amounts Tax/);
  assert.deepEqual(JSON.parse(JSON.stringify(grouped.import.titles)),[[1,[['A','Orders by quarter (USD)']]]]);
  const wide=Array.from({length:20},(_,c)=>'c'+c);
  const [crowded]=normalizeGrids([{name:'crowded',rows:[['Report'],Array.from({length:17},(_,c)=>c+1),wide,wide.map((_,c)=>c)]}]);
  assert.equal(crowded.import.titles,undefined);
  const [plain]=normalizeGrids([{name:'plain',rows:[['id','amount'],[1,2]]}]);
  assert.equal(plain.import.titles,undefined);
}
// A file's cell indent goes with the table in its import record. Excel sets a label under another by the cell's
// alignment indent, which no value holds: the EIA's housing units by region and division ("West" over "Mountain" over
// "Mountain North") reached the engine as one flat list (fresh dev, 2026-12-04). Each data line's level is that of its
// first filled cell, in runs [line, level, lines] over the CSV's lines under its header, blank lines counted; an
// indent from the right (a figure's) is none, a total line set aside takes no line, the summaries table carries
// none, and a workbook no cell of which indents has no levels at all.
{
  const indented=(rows,cells)=>{
    const book=XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(book,XLSX.utils.aoa_to_sheet(rows),'data');
    const zip=XLSX.CFB.read(XLSX.write(book,{type:'buffer',bookType:'xlsx'}),{type:'buffer'});
    const part=name=>zip.FileIndex[zip.FullPaths.findIndex(path=>path.endsWith(name))];
    const format=(level,side)=>'<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1"><alignment horizontal="'+side+'" indent="'+level+'"/></xf>';
    const styles=part('xl/styles.xml'),sheet=part('xl/worksheets/sheet1.xml');
    styles.content=Buffer.from(Buffer.from(styles.content).toString('utf8').replace(/<cellXfs[^>]*>([\s\S]*?)<\/cellXfs>/,
      (all,first)=>'<cellXfs count="4">'+first+format(1,'left')+format(2,'left')+format(1,'right')+'</cellXfs>'));
    let xml=Buffer.from(sheet.content).toString('utf8');
    for(const [address,style] of cells){
      assert.ok(xml.includes('<c r="'+address+'"'),address);
      xml=xml.replace('<c r="'+address+'"','<c r="'+address+'" s="'+style+'"');
    }
    sheet.content=Buffer.from(xml);
    return WORKBOOK_IMPORT.convert({buffer:XLSX.CFB.write(zip,{fileType:'zip',type:'buffer'})},XLSX,UPLOAD_LIMITS);
  };
  const rows=[['Housing units by area'],['Area','Homes','Rooms'],['West',27.72,16.97],['Mountain',9.22,6.06],['Mountain North',4.62,3.1],
    ['Mountain South',4.6,2.96],['Pacific',18.51,10.91],[],['South',46.84,30.29],['South Atlantic',24.84,15.25],['Total',74.56,47.26],
    ['East South Central',7.38,5.17]];
  const read=indented(rows,[['A4',1],['A5',2],['A6',2],['A7',1],['A10',1],['A11',1],['A12',1],['B3',3],['B9',3]]);
  assert.equal(read.ok,true,read.error);
  assert.equal(read.sheets[0].csv.split('\n')[3],'Mountain North,4.62,3.1');
  assert.deepEqual(JSON.parse(JSON.stringify(read.sheets[0].import.indentLevels)),[[1,1,1],[2,2,2],[4,1,1],[7,1,2]]);
  assert.equal(read.sheets[1].import.section,'summaries');
  assert.equal(read.sheets[1].import.indentLevels,undefined);
  const flat=indented(rows,[['B3',3],['B9',3]]);
  assert.equal(flat.ok,true,flat.error);
  assert.equal(flat.sheets[0].import.indentLevels,undefined);
  assert.equal(flat.sheets[0].csv,read.sheets[0].csv);
  const [live]=normalizeGrids([{name:'data',rows}]);
  assert.equal(live.import.indentLevels,undefined);
  // The Excel task pane sends the same indents with its grid (office/excel/host.js): the same levels, the same CSV.
  const [hosted]=normalizeGrids([{name:'data',rows,indents:[[3,0,1],[4,0,2],[5,0,2],[6,0,1],[9,0,1],[10,0,1],[11,0,1]]}]);
  assert.deepEqual(JSON.parse(JSON.stringify(hosted.import.indentLevels)),[[1,1,1],[2,2,2],[4,1,1],[7,1,2]]);
  assert.equal(hosted.csv,read.sheets[0].csv);
  const [junk]=normalizeGrids([{name:'data',rows,indents:[[3,0,0],[-1,0,2],['4',0,2],[4,0,'x'],null]}]);
  assert.equal(junk.import.indentLevels,undefined);
}
// A cell that holds 85 and shows "$85.00" is "85" in the CSV, and nothing said what the rents were in: 10 of 83 real
// workbooks show their currency by the number format alone (2026-12-29). The record carries what a format shows on either
// side of its number, one entry for each two texts of a column, its runs of lines; the CSV is the one of plain numbers.
{
  const rows=[['Unit','Monthly','Berlin','Weight','Share','Mixed','Plain','Booked'],['A1',85,90.5,12.5,0.2,10,7,1200],['A2',155,80.25,3,0.35,20,8,-90],[],
    ['B1','free',40,7,0.075,30,9,40],['B2',1210,41,8,0.5,40,10,0]];
  const down={B:'"$"#,##0.00',C:'[$€-407] #,##0.00',D:'0.0" kg"',E:'0.0%',F:['"$"0','[$£-809]0','"$"0','"$"0'],G:'General',
    H:'_("$"* #,##0.00_);_("$"* \\(#,##0.00\\);_("$"* "-"??_);_(@_)'};
  const lines=[2,3,5,6],formats={};
  for(const [column,format] of Object.entries(down))lines.forEach((line,i)=>{if(column+line!=='B5')formats[column+line]=Array.isArray(format)?format[i]:format;});
  const written=(cells,shown)=>{
    const sheet=XLSX.utils.aoa_to_sheet(cells),book=XLSX.utils.book_new();
    for(const [address,format] of Object.entries(shown))sheet[address].z=format;
    XLSX.utils.book_append_sheet(book,sheet,'Rents');
    const read=WORKBOOK_IMPORT.convert({buffer:XLSX.write(book,{type:'buffer',bookType:'xlsx'})},XLSX,UPLOAD_LIMITS);
    assert.equal(read.ok,true,read.error);
    return read.sheets;
  };
  const beside=sheet=>JSON.parse(JSON.stringify(sheet.import.besideNumbers||null));
  const [read]=written(rows,formats),shares=Object.fromEntries(lines.map(line=>['E'+line,'0.0%']));
  assert.deepEqual(beside(read),[['B','$','',[[0,2],[4,1]]],['C','€ ','',[[0,2],[3,2]]],['D','',' kg',[[0,2],[3,2]]],
    ['F','$','',[[0,1],[3,2]]],['F','£','',[[1,1]]],['H','$','',[[0,2],[3,2]]]]);
  const [bare]=written(rows,shares);
  assert.equal(bare.csv,read.csv);
  assert.equal(read.csv.split('\n')[1],'A1,85,90.5,12.5,20%,10,7,1200');
  assert.equal(bare.import.besideNumbers,undefined);
  // What a format that counts in thousands shows after a number is no word of the number the cell holds; a code of digits,
  // a day, a fraction or a scientific number shows none.
  const said=format=>beside(written([['Item','Value'],['a',85],['b',90]],{B2:format,B3:format})[0]);
  assert.deepEqual(['"$"#,##0.0,"K"','0" kr"','"R$ "#,##0.00','[$USD] #,##0.00','[Red]"€"0;[Blue]"€"0'].map(said),
    [['$',''],['',' kr'],['R$ ',''],['USD ',''],['€','']].map(two=>[['B',...two,[[0,2]]]]));
  assert.deepEqual(['General','00000','# ?/?','0.00E+00','#,##0','@','0.0','"'+'x'.repeat(33)+'"0'].map(said),Array(8).fill(null));
  // The lines set apart as totals are a sheet of their own, and so are their texts.
  const [data,totals]=written([['Unit','Monthly'],['A1',85],['A2',155],['Total',240]],{B2:'"$"0',B3:'"$"0',B4:'"US$"0'});
  assert.equal(totals.import.section,'summaries');
  assert.deepEqual([beside(data),beside(totals)],[[['B','$','',[[0,2]]]],[['B','US$','',[[0,1]]]]]);
  assert.equal('summaryBesideNumbers' in totals.import,false);
  // A live host sends each column's commonest format and the cells that differ (Code.js, office/excel/host.js).
  const [live]=normalizeGrids([{name:'Rents',rows:[['Unit','Monthly'],['A1',85],['A2',155],['B1',1210]],columnFormats:[{f:'General'},{f:'"$"#,##0.00',x:[[2,'[$€-2]0']]}],errorCells:[],merges:[]}]);
  assert.deepEqual(beside(live),[['B','$','',[[0,1],[2,1]]],['B','€','',[[1,1]]]]);
}
// A tab's name is its person's, not the interim .xlsx format's (2026-12-25): one Google Sheets tab called "Q1/Q2" failed
// the read of the whole spreadsheet ("Sheet name cannot contain : \\ / ? * [ ]"), as did two tabs alike in their first 31
// letters, and a longer name was cut there, so the tab in view was never found by it. Each tab is read alone, named whole.
{
  const pets=(name,rows)=>({name,rows:rows||[['Pet','Weight'],['Rex',12],['Tom',4]],columnFormats:[{f:'General'},{f:'General'}],errorCells:[],merges:[]});
  const names=['Pets','Q1/Q2','Cost: 2026','Why?','50% * plan','Income [actual]','History',"'26"];
  const read=WORKBOOK_IMPORT.convert({grids:names.map(name=>pets(name)),leaveOut:true},XLSX,UPLOAD_LIMITS);
  assert.equal(read.ok,true,read.error);
  assert.equal(JSON.stringify([read.sheets.map(sheet=>sheet.name),read.sheets.map(sheet=>sheet.import.sourceSheet),read.leftOut]),JSON.stringify([names,names,[]]));
  assert.equal(new Set(read.sheets.map(sheet=>sheet.csv)).size,1,'a tab reads the same under any name');
  const alike=['Customer satisfaction survey 2026 - North','Customer satisfaction survey 2026 - South'];
  const long=WORKBOOK_IMPORT.convert({grids:alike.map(name=>pets(name)),leaveOut:true},XLSX,UPLOAD_LIMITS);
  assert.equal(JSON.stringify(long.sheets&&long.sheets.map(sheet=>sheet.import.sourceSheet)),JSON.stringify(alike),long.error);
  // A name longer than a sheet's may be (nameChars, counted as the server counts) is cut to it: the tab was attached and
  // every question on it refused, "display name is too long".
  const wordy='\u{1F43E}'.repeat(100)+'n'.repeat(100),cut=WORKBOOK_IMPORT.convert({grids:[pets(wordy)],leaveOut:true},XLSX,UPLOAD_LIMITS);
  assert.equal(cut.ok,true,cut.error);
  assert.equal(JSON.stringify([cut.sheets[0].name,cut.sheets[0].import.sourceSheet]),JSON.stringify(Array(2).fill('\u{1F43E}'.repeat(100)+'n'.repeat(28))));
  // A Google Sheets cell holds 50,000 characters, an .xlsx cell 32,767: the text is read whole.
  const note='n'.repeat(49999)+'!',noted=WORKBOOK_IMPORT.convert({grids:[pets('Pets'),pets('Notes',[['Note','Count'],[note,1],['short',2]])],leaveOut:true},XLSX,UPLOAD_LIMITS);
  assert.equal(noted.ok,true,noted.error);
  assert.equal(noted.sheets[1].csv,'Note,Count\n'+note+',1\nshort,2');
  // The tabs' problems stay their own: one that cannot be read is left out by its name, and the others come back.
  const broken=WORKBOOK_IMPORT.convert({grids:[pets('Pets'),pets('Q1/Q2',[['A','B'],null])],leaveOut:true},XLSX,UPLOAD_LIMITS);
  assert.equal(broken.ok,true,broken.error);
  assert.equal(JSON.stringify([broken.sheets.map(sheet=>sheet.name),broken.leftOut.map(tab=>tab.name)]),JSON.stringify([['Pets'],['Q1/Q2']]));
}
console.log('workbook layout: checks passed (including source-row lineage, 3 downloaded originals, 3 timezones, 2 date systems, host grids and the cell indent of a file and of the Excel pane)');
