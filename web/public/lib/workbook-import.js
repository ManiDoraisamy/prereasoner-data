// Shared spreadsheet normalization. Preserve data and positions, name messy
// columns deterministically, and describe uncertainty without inventing values.
(function(root){
  'use strict';
  const filled=v=>v!==null&&v!==undefined&&v!==''&&(typeof v!=='string'||v.trim()!=='');
  const text=v=>typeof v==='string'&&v.trim()!=='';
  const DAY=86400000;
  // SheetJS reads an elapsed-time cell ([h]:mm) as a Date near its epoch. Give back the time the sheet
  // shows, in hours and minutes and, where its format or the time itself has them, seconds: "27:30",
  // "0:18:45". The day count Excel stores went in until 2026-12-25, 1.1458 for 27:30, and nothing said it was
  // a time: a timesheet's hours were added up in days. root.NUMBER_FORMAT (lib/number-format.js) decides which
  // formats are elapsed. In the 1900 system SheetJS counts Excel's fictitious 1900-02-29, so counts
  // below 61 days read one high.
  function elapsedText(date,date1904,format){
    const from=date.getTime()-(date1904?Date.UTC(1904,0,1):Date.UTC(1899,11,30));
    const count=!date1904&&from<61*DAY?from-DAY:from,size=Math.abs(count),two=n=>String(n).padStart(2,'0');
    const part=size%1000?'.'+String(size%1000).padStart(3,'0').replace(/0+$/,''):'';
    const seconds=size%60000||root.NUMBER_FORMAT.codes(format).includes('s')?':'+two(Math.floor(size/1000)%60)+part:'';
    return (count<0?'-':'')+Math.floor(size/3600000)+':'+two(Math.floor(size/60000)%60)+seconds;
  }
  // A date as text: its day, and its time where it has one, neither shifted by a timezone (Excel's dates carry
  // none) nor cut to a day; an elapsed time as elapsedText gives it.
  function dateText(date){
    if(date.elapsed)return date.elapsed;
    const iso=date.toISOString();
    return iso.endsWith('T00:00:00.000Z')?iso.slice(0,10):iso.slice(0,-1);
  }
  // A number as the file holds it, in plain digits. Left to SheetJS, the CSV gave a number as Excel's General format
  // shows it in a narrow cell, eleven characters wide: 2209131137.42 went out as 2209131137, 0.123456789012 as
  // 0.123456789, and the thirteen digits 1234567890123 as 1.23457E+12, six of them. A tax table's lines no longer
  // added up to its total (Illinois' monthly collections, 2026-12-04) and every answer was computed from rounded
  // figures: 56,748 of the 413,490 numbers in the fresh dev workbooks went out rounded. The digits are Excel's own
  // precision, fifteen significant ones, which every number typed into a sheet comes back from exactly and which
  // drop the binary error a file stores (39459.99999999999 for 39460, 0.30000000000000004 for 0.3); a whole number
  // is whole (a sixteen-digit code a program wrote keeps its last digit). Never an exponent (engine/tables.py
  // sheet_cell takes plain digits for a number), and at most the twenty decimal places the engine's numbers keep
  // (engine/numeric.py MAX_DECIMAL_SCALE): past them a cell would be no number there.
  const SIGNIFICANT=15,MAX_FRACTION=20;
  function numberText(stored){
    const value=Number.isInteger(stored)||!Number.isFinite(stored)?stored:Number(stored.toPrecision(SIGNIFICANT));
    const shortest=String(value),at=shortest.indexOf('e');
    if(at<0&&(shortest.split('.')[1]||'').length<=MAX_FRACTION)return shortest;
    if(at>=0&&shortest[at+1]==='+'){
      const [whole,fraction='']=shortest.slice(0,at).split('.');
      return whole+fraction+'0'.repeat(Number(shortest.slice(at+2))-fraction.length);
    }
    const fixed=value.toFixed(MAX_FRACTION).replace(/0+$/,'').replace(/\.$/,'');
    return fixed==='-0'?'0':fixed;
  }
  // What a number format shows before and after its number, which the number does not hold: ["$",""] of "$"#,##0.00,
  // [""," kr"] of #,##0 "kr"; null where it shows no letter and no currency sign. Read off the number 1 as the reader writes
  // it under the format: a section that names a locale alone ([$-409]) shows nothing, and a sign may stand unquoted (£#,##0).
  // A format that shows 1 as another number (thousands, millions) says nothing after it of the number the file holds.
  function besideNumber(format,XLSX,most){
    const plain=format.replace(/\[\$-[^\]]*\]/g,'').replace(/"[^"]*"|\\.|\[[^\]]*\]|[^\x00-\x7f]+/g,part=>part.charCodeAt(0)>127?'"'+part+'"':part);
    let shown;
    try{shown=XLSX.SSF.format(plain,1);}catch(_){return null;}
    const [,before='',digits='',after='']=/^(\D*)([\d.,]+)(\D*)$/.exec(shown)||[];
    const said=[before.trimStart(),Number(digits)===1?after.trimEnd():''].map(part=>part.length<=most&&/[\p{L}\p{Sc}]/u.test(part)?part:'');
    return said[0]||said[1]?said:null;
  }
  function normalize(sheet,XLSX,options){
    if(!sheet['!ref'])return null;
    const date1904=Boolean(options&&options.date1904),plainText=Boolean(options&&options.plainText);
    const bounds=XLSX.utils.decode_range(sheet['!ref']);
    const cellAt=(r,c)=>sheet['!data']?sheet['!data'][r+bounds.s.r]?.[c+bounds.s.c]
      :sheet[XLSX.utils.encode_cell({r:r+bounds.s.r,c:c+bounds.s.c})];
    // SheetJS otherwise localizes date objects during extraction. Excel/Sheets
    // cells are timezone-free: keep their wall-clock value across browser zones.
    const raw=XLSX.utils.sheet_to_json(sheet,{header:1,raw:true,defval:null,blankrows:true,UTC:true});
    const formulaWarnings=new Set();
    raw.forEach((row,r)=>row.forEach((value,c)=>{
      const cell=cellAt(r,c);
      if(cell&&cell.t==='e'){
        row[c]=cell.w||Object.keys(ERROR_CODES).find(key=>ERROR_CODES[key]===cell.v)||'#VALUE!';
        formulaWarnings.add(XLSX.utils.encode_col(c+bounds.s.c));
      }else if(cell&&cell.f&&cell.v==null){
        row[c]='#UNAVAILABLE!';formulaWarnings.add(XLSX.utils.encode_col(c+bounds.s.c));
      }else if(cell&&cell.t==='n'&&typeof value==='number'&&root.NUMBER_FORMAT.isPercent(cell.z)){
        // A percentage cell is the percent the sheet shows, as a CSV export of it reads: 0.2 under 0%
        // is 20%. The stored fraction went in as 0.2, and a "tax percent" column applied 20% as 0.2%
        // (release review, revision 2, 2026-10-07). toPrecision(15) drops the binary error of the * 100.
        row[c]=Number((value*100).toPrecision(15))+'%';
      }else if(value instanceof Date&&Number.isNaN(value.getTime())){
        // A cell of text under a date format ("Oct.3" in a column formatted d-mmm, a header "Total Population
        // 1/1/2025" formatted m/d/yy) comes from the reader as a date that is none. It is the text the cell holds:
        // turned into a date string it threw, and the whole upload failed with "Invalid time value" (five of the
        // real government workbooks asked on 2026-11-30).
        row[c]=typeof cell?.v==='string'?cell.v:cell?.w??null;
      }
    }));
    raw.forEach((r,i)=>r.forEach((v,c)=>{
      const cell=v instanceof Date&&cellAt(i,c);
      if(cell&&root.NUMBER_FORMAT.isElapsed(cell.z))v.elapsed=elapsedText(v,date1904,cell.z);
    }));
    let width=0;
    raw.forEach(r=>r.forEach((v,c)=>{if(filled(v))width=Math.max(width,c+1);}));
    if(!width)return null;
    const rows=raw.map(r=>Array.from({length:width},(_,c)=>r[c]??null));
    const count=r=>r.filter(filled).length;
    const letter=c=>XLSX.utils.encode_col(c+bounds.s.c);
    const merges=sheet['!merges']||[];
    // Prefer a text header row. Blank or repeated labels retain their positions;
    // when no header is identifiable, neutral column letters preserve all rows. Every cell of a web page is a text, its
    // figures too: one that holds a digit and no letter ("$1,250.75", "03/04/2026", "0012") is no word of a header.
    const figure=v=>typeof v==='number'||plainText&&text(v)&&/\d/.test(v)&&!/\p{L}/u.test(v),word=v=>text(v)&&!figure(v);
    const warnings=[];
    if(formulaWarnings.size)warnings.push('Formula results are unavailable in columns '+[...formulaWarnings].join(', ')+'. Error markers were kept; these cells are not numbers.');
    // A header may name its columns by years across ("Field", 1978, 1983, ... over each field's counts): beside a
    // word, three or more whole numbers that read as years, rising or falling along the line, and nothing else.
    // Read as a line of figures, the table had no header at all and every column a letter for a name (the NSF's
    // doctorates by field, 2026-11-28). A line of other figures is still no header.
    const year=v=>figure(v)&&Number.isInteger(Number(v))&&v>=1000&&v<=2999;
    const yearsAcross=r=>{
      const years=r.filter(year).map(Number);
      return years.length>=3&&r.some(word)&&r.every(v=>!filled(v)||word(v)||year(v))
        &&(years.every((v,i)=>!i||v>years[i-1])||years.every((v,i)=>!i||v<years[i-1]));
    };
    const named=v=>text(v)?v.trim():year(v)?String(v):'';
    let start=rows.findIndex((r,i)=>i<64&&r.every(word));
    if(start<0)start=rows.findIndex((r,i)=>i<64&&count(r)>=2&&count(r)*3>=width*2&&r.every(v=>!filled(v)||word(v)));
    // A year merged over its group of columns ("2006" over its rates, total and four quarters) names each of them:
    // counted as one cell, a line of years by group fell short of two thirds of the width and the sheet had no header
    // (the IRS's excise taxes by fiscal year, 2026-12-02).
    const spanned=(r,i)=>r.reduce((n,v,c)=>n+(!filled(v)?0:Math.max(1,...merges.filter(m=>m.s.r===i+bounds.s.r&&m.s.c===c+bounds.s.c).map(m=>m.e.c-m.s.c+1))),0);
    if(start<0)start=rows.findIndex((r,i)=>i<64&&spanned(r,i)*3>=width*2&&yearsAcross(r));
    const inferredHeader=start>=0;
    if(!inferredHeader){start=-1;warnings.push('No header row was identified. All rows were kept with column-letter names.');}
    // A label merged down over the header's lines ("State" beside "Benefits" over "Total, Federal, State") sits in
    // the merge's first cell, above the line that names the other columns: the header cell under it is blank, and
    // the states' column was named "Column A" (MACPAC's Medicaid spending by state, 2026-11-28). It names its column.
    // The merge may be wider than its column ("Geographic area" merged over the states' column and an empty one beside
    // it, down the header's five lines): it names the first of its columns (the Census Bureau's school finances).
    const mergedDown=c=>{
      const at=start+bounds.s.r, column=c+bounds.s.c;
      const merge=merges.find(m=>m.s.c===column&&m.e.c>=column&&m.s.r<at&&m.e.r>=at);
      return merge?named(rows[merge.s.r-bounds.s.r]?.[c]):'';
    };
    const headers=inferredHeader?rows[start].map((v,c)=>filled(v)?v:(mergedDown(c)||v)):Array(width).fill(null);
    const unnamed=headers.map((v,c)=>c).filter(c=>!filled(headers[c]));
    // A merged header can span multiple fields; preserve each cell position.
    if(unnamed.some(c=>merges.some(m=>m.s.r<=start+bounds.s.r&&m.e.r>=start+bounds.s.r&&m.s.c<=c+bounds.s.c&&m.e.c>=c+bounds.s.c)))
      warnings.push('A merged header covers several columns; their positions distinguish the fields.');
    const below=c=>rows.slice(start+1).map(r=>r[c]).filter(filled);
    const unnamedPopulated=unnamed.filter(c=>below(c).length);
    // Suspected header shifts must not bind amount to currency or customer to ID.
    // Keep the data with neutral positional names and a visible warning.
    const last=width-1, share=(c,test)=>below(c).filter(test).length/Math.max(1,below(c).length);
    const shifted=unnamedPopulated.length===1&&unnamedPopulated[0]===last&&unnamed.length===1&&share(last,figure)>=0.8
       &&share(last-1,v=>typeof v==='string'&&!/^-?[\d.,]+$/.test(v.trim()))>=0.8;
    if(shifted)warnings.push('Headers may be shifted relative to the cells. All columns were kept with column-letter names; refer to their letters when asking a question.');
    if(start>0&&rows.slice(0,start).some(r=>count(r)===width)){
      warnings.push('An earlier populated row may be data. All rows were kept with column-letter names.');
      start=-1;
    }
    const keep=Array.from({length:width},(_,c)=>c);
    let columns=keep.map(c=>!shifted&&start>=0&&named(headers[c])?named(headers[c]):'Column '+letter(c));
    if(unnamedPopulated.length&&start>=0&&!shifted)warnings.push('Unnamed columns '+unnamedPopulated.map(letter).join(', ')+' were kept with column-letter names.');
    // A header may stand on several lines: a label over a group of columns ("Federal sources" over "Total" and
    // "Title I"), a name written down its column ("General" over "formula" over "assistance"), a blank line between
    // them. Every such line above the header's own names the columns under it, the upper line first. A year printed
    // over its columns ("2024" merged over "Number of Mines" and "Production") names them as a word does: left out,
    // the two years' columns were told apart only by their letters (the EIA's coal production by state, 2026-11-28).
    // Read from the one line directly above, and only where it was merged, three sources of revenue each named
    // "Total 1" were told apart by their letters and no question could name one (the Census Bureau's school finances,
    // 2026-11-29). A name line holds short texts and years only. A line whose cells fill the first columns with no
    // gap and no cell merged across columns is a title, and so is one cell alone unless it is merged across columns
    // beyond the first: a title and everything above it name nothing. A blank line ends the header too, unless a cell
    // merged down to the header's own line spans it (the first column's label, merged down five lines, one of them
    // blank): a page's titles stand over a blank line, and beside them a wide sheet holds the titles and notes of its
    // other pages, which fill no first columns (the FAA's airmen by year, a hundred columns: "as of December 31"
    // would have named every year).
    const upper=[];
    if(start>0&&!shifted){
      const mergedAcross=(r,c)=>merges.some(m=>m.s.r<=r+bounds.s.r&&m.e.r>=r+bounds.s.r&&m.s.c<=c+bounds.s.c&&m.e.c>=c+bounds.s.c&&m.e.c>m.s.c);
      const reach=merges.filter(m=>m.s.r<start+bounds.s.r&&m.e.r>=start+bounds.s.r).map(m=>m.s.r-bounds.s.r);
      const top=reach.length?Math.min(...reach):start;
      for(let r=start-1;r>=0&&upper.length<6;r--){
        const at=rows[r].map((v,c)=>filled(v)?c:-1).filter(c=>c>=0);
        if(!at.length){if(r<top)break;continue;}
        const across=at.some(c=>mergedAcross(r,c));
        const names=rows[r].every(v=>!filled(v)||year(v)||(word(v)&&v.trim().length<=60));
        const title=at.length===1?at[0]===0||!across:at.every((c,i)=>c===i)&&!across;
        if(!names||title)break;
        upper.push(r);
      }
    }
    if(upper.length){
      const headRow=start+bounds.s.r;
      // What a name line says over a column: the cell of a merge that covers it there and ends above the header's
      // line (one that reaches it names its column already, mergedDown); its own cell; or the nearest cell to its
      // left on that line when that cell is a label over a group: unmerged, over a column the header names, with
      // nothing directly under it, it reaches to the next cell of its line.
      const coveredOn=(r,j)=>merges.some(m=>m.s.r<=r+bounds.s.r&&m.e.r>=r+bounds.s.r&&m.s.c<=j+bounds.s.c&&m.e.c>=j+bounds.s.c);
      // A column the header names with nothing over it from this line down: only the header's own line says what it is.
      const bare=(r,j)=>{
        if(j>=width||filled(rows[r][j])||coveredOn(r,j)||!filled(headers[j]))return false;
        for(let line=r+1;line<start;line++)if(filled(rows[line][j])||coveredOn(line,j))return false;
        return true;
      };
      // Labels directly over names are labels over groups only where the sheet shows it: the header's names repeat
      // in blocks of one width, the labels stand that width apart, one inside each block, over nothing else ("Balance",
      // "Exports" and "Imports", each centred over "Total", "Goods", "Services"; a label at its block's first column
      // reads the same). The blocks are those of the one place the names repeat from; none where two places fit.
      const grouped=new Map();
      const blocks=r=>{
        if(grouped.has(r))return grouped.get(r);
        const labels=rows[r].map((v,j)=>j).filter(j=>filled(rows[r][j])&&!coveredOn(r,j)&&filled(headers[j])&&filled(rows[r+1]?.[j]));
        const every=rows[r].filter(filled).length;
        const span=labels.length>=2?labels[1]-labels[0]:0;
        const found=[];
        if(span>=2&&labels.length===every&&labels.every((j,k)=>!k||j-labels[k-1]===span)){
          for(let from=Math.max(0,labels[0]-span+1);from<=labels[0]&&from+labels.length*span<=width;from++){
            const names=k=>JSON.stringify(Array.from({length:span},(_,i)=>named(headers[from+k*span+i])));
            if(labels.every((label,k)=>names(k)===names(0)&&Array.from({length:span},(_,i)=>from+k*span+i).every(j=>j===label||bare(r,j))))found.push(from);
          }
        }
        const held=found.length===1?labels.map((label,k)=>({from:found[0]+k*span,to:found[0]+(k+1)*span-1,label})):[];
        grouped.set(r,held);
        return held;
      };
      const over=(r,c)=>{
        const R=r+bounds.s.r, C=c+bounds.s.c;
        const covering=column=>merges.find(m=>m.s.r<=R&&m.e.r>=R&&m.s.c<=column&&m.e.c>=column);
        const merge=covering(C);
        if(merge)return merge.e.r<headRow?named(rows[merge.s.r-bounds.s.r]?.[merge.s.c-bounds.s.c]):'';
        const block=blocks(r).find(held=>c>=held.from&&c<=held.to);
        if(block)return named(rows[r][block.label]);
        if(filled(rows[r][c])){
          // Its own cell. Directly over a name, with a bare column beside it, it may be a part of its column's name
          // ("General" over "formula") or a label over that column and its neighbours ("Red meat" over "Beef", beside
          // "Veal"): nothing on the sheet says which, and it names nothing.
          const ambiguous=filled(headers[c])&&filled(rows[r+1]?.[c])&&bare(r,c+1);
          return ambiguous?'':named(rows[r][c]);
        }
        for(let left=c-1;left>=0;left--){
          if(covering(left+bounds.s.c))return '';
          if(!filled(rows[r][left]))continue;
          // Nothing directly under a label over a named column: it stands over its group, and reaches to the next cell
          // of its line. Directly over a name, it reaches no further than its block.
          return filled(headers[left])&&!filled(rows[r+1]?.[left])?named(rows[r][left]):'';
        }
        return '';
      };
      columns=columns.map((name,i)=>{
        const c=keep[i];
        // A column the header leaves unnamed and no line fills is no column of the table: nothing names it (its
        // header cell goes out empty, below).
        if(!named(headers[c])&&!below(c).length)return name;
        const parts=[];
        for(const r of [...upper].reverse()){
          const part=over(r,c);
          if(part&&part!==parts[parts.length-1])parts.push(part);
        }
        const own=named(headers[c]);
        if(own&&parts[parts.length-1]===own)parts.pop();
        return parts.length?parts.join(' ')+(own?' '+own:''):name;
      });
    }
    columns=columns.map(name=>name.replace(/[\uD800-\uDFFF]/gu,'\uFFFD'));
    const names=new Set(), duplicates=columns.filter((name,i)=>columns.some((other,j)=>j!==i&&other.toLowerCase()===name.toLowerCase()));
    const byteLength=value=>Array.from(value).reduce((sum,char)=>sum+(char.codePointAt(0)<128?1:char.codePointAt(0)<2048?2:char.codePointAt(0)<65536?3:4),0);
    // A name over PostgreSQL's 63 bytes keeps its start and its end around an ellipsis, as
    // engine/column_names.py does: a Forms grid's "...service? [Speed]" and "...service? [Support]"
    // differ only at the end, and keeping only the start made them one repeated field (2026-10-04).
    const shorten=(value,suffix)=>{
      const points=Array.from(value), budget=63-byteLength(suffix);
      if(byteLength(value)<=budget)return value+suffix;
      const tail=[];
      for(let i=points.length-1;i>=0&&byteLength(points[i]+tail.join(''))<=16;i--)tail.unshift(points[i]);
      const room=budget-byteLength('…')-byteLength(tail.join('')), head=[];
      for(const point of points){if(byteLength(head.join('')+point)>room)break;head.push(point);}
      return head.join('')+'…'+tail.join('')+suffix;
    };
    columns=columns.map((name,c)=>{
      const suffix=' [column '+letter(c)+']';
      let candidate=duplicates.includes(name)||byteLength(name)>63?shorten(name,suffix):name;
      let counter=1;
      while(names.has(candidate.toLowerCase()))candidate=shorten(name,suffix+' '+(++counter));
      names.add(candidate.toLowerCase());return candidate;
    });
    if(duplicates.length)warnings.push('Repeated headers were kept and distinguished by column letter: '+[...new Set(duplicates)].join(', ')+'.');
    if(columns.some((name,i)=>name!==String(headers[i]||'').trim()&&byteLength(String(headers[i]||''))>63))warnings.push('Long field names were shortened with column-letter suffixes for stable database identifiers.');
    // A column the header leaves unnamed and no line fills is empty on the sheet: a blank column between tables side
    // by side (the Census Bureau's state-to-state flows beside its in- and out-movers by state, 2026-12-01), or a
    // blank margin. Its header cell goes out empty, as the sheet leaves it, so the engine's sheet compiler sees the
    // gap and cuts its tables there (engine/sheet/compiler.py _column_groups); named "Column E", it was a column of
    // the table and the two tables were read as one. One after the last column that holds cells keeps its name: the
    // engine trims a CSV's trailing empty columns, and the map must keep its width. The column map binds each column
    // by the name the engine gives its header cell (engine/column_names.py canonical_columns: an empty cell by its
    // place in the CSV), since the engine checks the map against the CSV's own columns.
    const engineNames=cells=>{
      const names=cells.map((name,i)=>String(name).replace(/[\uD800-\uDFFF]/gu,'\uFFFD').trim()||'Column '+XLSX.utils.encode_col(i));
      const counts=new Map();
      names.forEach(name=>counts.set(name.toLowerCase(),(counts.get(name.toLowerCase())||0)+1));
      const used=new Set();
      return names.map((name,i)=>{
        const suffix=' [column '+XLSX.utils.encode_col(i)+']';
        let candidate=counts.get(name.toLowerCase())>1||byteLength(name)>63?shorten(name,suffix):name;
        let counter=1;
        while(used.has(candidate.toLowerCase()))candidate=shorten(name,suffix+' '+(++counter));
        used.add(candidate.toLowerCase());return candidate;
      });
    };
    const lastHeld=keep.reduce((at,c)=>named(headers[c])||below(c).length?c:at,-1);
    const header=columns.map((name,i)=>keep[i]<lastHeld&&!named(headers[keep[i]])&&!below(keep[i]).length?'':name);
    const bound=engineNames(header);
    let end=rows.length;
    while(end>start+1&&!count(rows[end-1]))end--;
    // A separated, sparse final annotation block is metadata, not table rows.
    // Require an explicit note label: density alone would discard valid records.
    for(let i=start+1;i<end;i++){
      const values=rows[i].filter(filled);
      if(i>start+1&&!count(rows[i-1])&&values.length===1&&typeof values[0]==='string'&&
         /^(?:notes?|source|last reviewed|last updated)\s*:/i.test(values[0])&&
         rows.slice(i).every(r=>count(r)<=1)) {end=i;break;}
    }
    // The lines over the header that name no column (the name lines above go into the columns' names) are no rows of
    // the table, but they say what it is: its name, its period, the unit its figures are in ("Fiscal Years 2020 to
    // 2024 ($000)" over the Washington DOR's collections, "[Money amounts are in thousands of dollars]" over the IRS's
    // excise taxes). Read whole, the sheet compiler keeps them as the table's titles; left out, "over 100 million
    // dollars" could not be read as 100,000 in that table (fresh dev, 2026-12-02). The import record carries them,
    // nearest first, each line by how far over the CSV's header line it stands (the name lines not counted) and its
    // cells by column, within options.titles' bounds; the engine sets them over the header in the sheet it reads
    // (engine/tables.py table_grid). A line of more cells than a title holds ends them.
    const titles=[];
    const held=options&&options.titles;
    if(held&&start>0&&!shifted){
      const titleText=v=>{
        const said=v instanceof Date?dateText(v):String(v).trim();
        return Array.from(said.replace(/[\uD800-\uDFFF]/gu,'�')).slice(0,held.chars).join('');
      };
      let above=0;
      for(let r=start-1;r>=0&&titles.length<held.lines;r--){
        if(upper.includes(r))continue;
        above++;
        const at=rows[r].map((v,c)=>c).filter(c=>filled(rows[r][c]));
        if(!at.length)continue;
        if(at.length>held.cells)break;
        titles.push([above,at.map(c=>[letter(c),titleText(rows[r][c])])]);
      }
    }
    const data=[]; const skipped=[]; const summaryRows=[];
    // Each data line's cell indent, where the file holds one (cellIndents): that of the line's first filled cell, as
    // runs [line, level, lines] over the lines the CSV gives under its header line, its blank lines counted. A sheet
    // says which line stands under which by it ("West" over "Mountain" over "Mountain North"), and the engine reads
    // that from these levels and from the spaces a label begins with, which the CSV keeps (engine/tables.py
    // table_grid).
    const indentLevels=[];
    const indent=options&&options.indent;
    // The lines as the CSV gives them: the data lines with the sheet's blank lines between them kept as blank lines.
    // A blank line is how a sheet sets a block apart ("1964", a blank line, five regions, a blank line, "1965"): the
    // engine reads its tables' lines from this text with blank lines kept (engine/tables.py table_grid) and reads
    // such a block's label as the section of the lines under it, while every reader of the rows themselves skips a
    // blank line (engine/tables.py parse_rows, lib/shared.js parseCSV). Dropped here, the Census housing table's
    // years were 65 more data lines and no question could ask for a year's figures (2026-11-28).
    const lines=[],lineRows=[];
    const dataSourceRows=[],summarySourceRows=[];
    // What the number formats show beside a column's numbers ("$85.00" of a cell that holds 85), which the CSV's digits
    // leave out: a sheet of rents under "$" formats said nowhere what they are in, and "what is the total in euros?" could
    // not be answered (10 of 83 real workbooks show their currency so alone, 2026-12-29). One entry [column letter, before,
    // after, [[line, lines], ...]] for each two texts a column shows, its runs over the lines the CSV gives under its
    // header line, as the cell indents' above: a blank line ends a run, a line of the column that holds no number does not.
    // `of`: the row each line is, undefined for a blank one.
    const formats=new Map();
    const beside=of=>{
      const shown=[];
      for(const c of keep){
        const texts=new Map();let run=null,last=null;
        of.forEach((i,line)=>{
          if(i===undefined){last=null;return;}
          if(typeof rows[i][c]!=='number')return;
          const format=cellAt(i,c)?.z;
          if(!formats.has(format))formats.set(format,format?besideNumber(format,XLSX,options&&options.besideChars):null);
          const said=formats.get(format),key=said&&said.join('\n');
          if(said&&key===last){run[1]=line+1-run[0];return;}
          last=key;
          if(!said)return;
          if(!texts.has(key))shown.push(texts.set(key,[letter(c),...said,[]]).get(key));
          texts.get(key)[3].push(run=[line,1]);
        });
      }
      return shown;
    };
    // Compact positional lineage: [output row index, original 1-based sheet row,
    // run length]. Gaps and separated totals start a new run; repeated data rows
    // remain different source observations. No source values are inferred here.
    const sourceRows=positions=>{
      const ranges=[];
      positions.forEach((source,index)=>{
        const last=ranges[ranges.length-1];
        if(last&&last[0]+last[2]===index&&last[1]+last[2]===source)last[2]++;
        else ranges.push([index,source,1]);
      });
      return {encoding:'ranges',count:positions.length,ranges};
    };
    if(merges.some(m=>m.e.r>=start+1+bounds.s.r&&m.s.r<end+bounds.s.r&&
        m.s.c<width+bounds.s.c&&m.e.c>=bounds.s.c))
      warnings.push('Merged data cells were kept as stored: blank cells were not filled with invented values.');
    for(let i=start+1;i<end;i++){
      if(!count(rows[i])){skipped.push(i+bounds.s.r+1);lines.push(null);lineRows.push(undefined);continue;}
      const row=rows[i];
      const values=row.filter(filled);
      // A row led by a total label sums rows above it, whatever else it carries ("Total, FR, 3" is
      // France's subtotal; "Total, 150, USD" names its currency). Kept as data, it was counted twice
      // without a word (2026-10-04). Beside names alone it sums nothing: it is the first name of a
      // header's second line ("Total | Withheld by employers [3] | Railroad retirement tax"), which left
      // the table with its columns named by their letters, or a heading over the lines after it
      // (2026-12-25). A figure has a digit before any letter; a name with its footnote does not.
      const summary=data.length&&typeof values[0]==='string'&&/^(grand total|sub[ -]?total|total)\s*:?$/i.test(values[0].trim())
        &&values.slice(1).some(value=>typeof value!=='string'||/^[^\p{L}]*\d/u.test(value));
      const normalizedRow=keep.map(c=>row[c]).map(v=>typeof v==='number'?numberText(v):v instanceof Date?dateText(v):v);
      if(summary){summaryRows.push(normalizedRow);summarySourceRows.push(i+bounds.s.r+1);}
      else{
        data.push(normalizedRow);dataSourceRows.push(i+bounds.s.r+1);lines.push(normalizedRow);lineRows.push(i);
        const first=indent?keep.find(c=>filled(row[c])):undefined;
        const level=first===undefined?0:indent(i+bounds.s.r,first+bounds.s.c);
        const last=indentLevels[indentLevels.length-1];
        if(level&&last&&last[1]===level&&last[0]+last[2]===lines.length-1)last[2]++;
        else if(level)indentLevels.push([lines.length-1,level,1]);
      }
    }
    if(summaryRows.length)warnings.push('Explicit total/subtotal rows were separated into a summaries table to avoid counting them twice.');
    if(!data.length)return null;
    while(lines.length&&!lines[lines.length-1])lines.pop();
    const blank=Array(columns.length).fill(null);
    const normalized=XLSX.utils.aoa_to_sheet([header,...lines.map(line=>line||blank)]);
    const besideNumbers=beside(lineRows),summaryBesideNumbers=beside(summarySourceRows.map(row=>row-bounds.s.r-1));
    return {csv:XLSX.utils.sheet_to_csv(normalized,{blankrows:true}),
      summaryCsv:summaryRows.length?XLSX.utils.sheet_to_csv(XLSX.utils.aoa_to_sheet([header,...summaryRows]),{blankrows:false}):null,import:{
      version:2,method:'deterministic-layout',headerRow:start<0?null:start+bounds.s.r+1,...(titles.length?{titles}:{}),
      ...(indentLevels.length?{indentLevels}:{}),...(besideNumbers.length?{besideNumbers}:{}),...(summaryBesideNumbers.length?{summaryBesideNumbers}:{}),
      dataRows:data.length,columns:keep.length,leftOutColumns:[],skippedBlankRows:skipped,warnings,
      columnBindings:keep.map((c,i)=>({name:bound[i],column:letter(c),originalHeader:start>=0?headers[c]:null})),
      sourceRange:sheet['!ref'],sourceRows:sourceRows(dataSourceRows),summarySourceRows:sourceRows(summarySourceRows),
      prefixRows:Math.max(0,start),suffixRows:rows.length-end,formulaValues:'cached-only',
    }};
  }
  // A host that reads live cells (the Excel task pane, the Sheets sidebar) passes grids instead of
  // file bytes: [{name, rows, formats, errors, merges, date1904}]. They are written as the .xlsx an
  // export of those cells would be, and the worker reads it like any upload, so ONE reader and ONE
  // normalize() decide headers, dates, durations, merged cells, totals and errors for every source.
  // The Sheets script sends formats and errors compactly instead: columnFormats, each column's format
  // once with the number cells that differ ({f, x: [[row, format]]}), and errorCells, the [row, column]
  // of each cell holding an error. Per-cell formats and flags were 14.7 MB of a six-tab export's 24.5 MB
  // read (2026-10-05). The Excel pane hands the worker the per-cell formats and errors Office.js reads,
  // with no transfer to shrink, and Sheets script v30 sends them too.
  //
  // Each grid is an .xlsx of its own, under one name of ours. A live host's tab is called what its person calls it, and
  // the format refuses many of those names ("Q1/Q2", "Why?", "History", two alike in their first 31 letters): written
  // under the tabs' own names in one file, one such tab failed the read of the whole spreadsheet (2026-12-25).
  const ERROR_CODES={'#NULL!':0x00,'#DIV/0!':0x07,'#VALUE!':0x0F,'#REF!':0x17,'#NAME?':0x1D,'#NUM!':0x24,'#N/A':0x2A};
  const GRID_SHEET='Sheet1',CELL_TEXT=32767;      // the most characters the format's cell holds; a Google Sheets cell holds 50,000
  function openGrid(grid,XLSX){
    const rows=grid.rows||[],columns=grid.columnFormats,long=[];
    const exceptions=columns&&columns.map(column=>new Map(column&&column.x||[]));
    const failing=grid.errorCells&&new Set(grid.errorCells.map(cell=>cell[0]+','+cell[1]));
    const formatAt=(r,c)=>columns?(exceptions[c]?.has(r)?exceptions[c].get(r):columns[c]?.f):grid.formats?.[r]?.[c];
    const errorAt=(r,c)=>failing?failing.has(r+','+c):Boolean(grid.errors?.[r]?.[c]);
    const written=XLSX.utils.aoa_to_sheet(rows.map((row,r)=>row.map((value,c)=>{
      if(typeof value!=='string'||value.length<=CELL_TEXT)return value===''?null:value;
      long.push([r,c,value]);
      return value.slice(0,CELL_TEXT);
    })));
    rows.forEach((row,r)=>row.forEach((value,c)=>{
      const address=XLSX.utils.encode_cell({r,c});
      if(errorAt(r,c)){
        written[address]={t:'e',v:ERROR_CODES[String(value)]??0x0F,w:String(value)};return;
      }
      const format=formatAt(r,c);
      if(typeof value==='number'&&written[address]&&format&&format!=='General')written[address].z=format;
    }));
    if(Array.isArray(grid.merges)&&grid.merges.length)written['!merges']=grid.merges;
    const book=XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(book,written,GRID_SHEET);
    if(grid.date1904)book.Workbook={WBProps:{date1904:true}};
    const {workbook,date1904}=openWorkbook(XLSX.write(book,{type:'array',bookType:'xlsx'}),XLSX);
    const sheet=workbook.Sheets[GRID_SHEET];
    for(const [r,c,text] of long){            // the text the format's cell could not hold, whole again
      const cell=sheet['!data']?.[r]?.[c];
      if(cell&&cell.t==='s')Object.assign(cell,{v:text,w:text});
    }
    return {sheet,date1904,indent:gridIndent(grid)};
  }
  // raw: a cell of a web page, which many programs write under the name .xls, is the text the page shows, as a .csv file's
  // is, and the engine reads each beside its column's others (engine/sheet/). Left to SheetJS, each was guessed by itself:
  // "0012" was 12, "20%" 0.2, 03/04/2026 the 4th of March in a column of days written day first, "1,50" 150 and "1.234,56"
  // 1.23456, and nothing said so (2026-12-29). A workbook's own cells are read the same with it.
  function openWorkbook(bytes,XLSX,bookFiles=false){
    const workbook=XLSX.read(new Uint8Array(bytes),{
      type:'array',dense:true,raw:true,
      cellFormula:true,cellDates:true,cellHTML:false,cellNF:true,cellStyles:false,bookVBA:false,bookFiles,
    });
    // Number formats are kept (cellNF) so an elapsed duration can be told from a date.
    return {workbook,date1904:Boolean(workbook.Workbook&&workbook.Workbook.WBProps&&workbook.Workbook.WBProps.date1904),
      plainText:workbook.bookType==='html'};
  }
  // The worksheets of an upload in their order, each with the name its person gave it: [{name, open()}], open giving
  // {sheet, date1904, plainText, indent}. A file's cells hold an indent its values do not (cellIndents); a live host sends the
  // indent of its label cells beside their values (gridIndent).
  function worksheets(data,XLSX){
    if(Array.isArray(data.grids))return data.grids.map((grid,index)=>({
      name:String(grid.name||'Sheet'+(index+1)),open:()=>openGrid(grid,XLSX)}));
    const {workbook,date1904,plainText}=openWorkbook(data.buffer,XLSX,true),indents=cellIndents(workbook,XLSX);
    return workbook.SheetNames.map(name=>({
      name,open:()=>({sheet:workbook.Sheets[name],date1904,plainText,indent:indents&&indents(name)})}));
  }
  // The cells a worksheet holds: from its first cell to the last row and the last column with a value or a
  // formula, or null when it holds none. A sheet formatted down a whole column declares all 1,048,576 rows though it
  // holds a few hundred, and one formatted across declares 16,384 columns: its declared range is not its size, and
  // a 49 KB workbook of 401 rows was refused as "more than 50,000 data rows" (2026-11-30). The add-ins read a tab
  // trimmed to what it holds; a file's worksheet is read the same.
  const holds=cell=>cell!=null&&cell.t!=='z'&&((cell.v!=null&&cell.v!=='')||cell.f!=null);
  function filledRange(sheet,XLSX){
    if(!sheet['!ref'])return null;
    const range=XLSX.utils.decode_range(sheet['!ref']);
    let lastRow=-1,lastColumn=-1;
    if(sheet['!data'])sheet['!data'].forEach((row,r)=>{if(row)row.forEach((cell,c)=>{
      if(holds(cell)){if(r>lastRow)lastRow=r;if(c>lastColumn)lastColumn=c;}
    });});
    else for(const address of Object.keys(sheet)){
      if(address[0]==='!'||!holds(sheet[address]))continue;
      const at=XLSX.utils.decode_cell(address);
      if(at.r>lastRow)lastRow=at.r;
      if(at.c>lastColumn)lastColumn=at.c;
    }
    if(lastRow<range.s.r||lastColumn<range.s.c)return null;
    return {s:range.s,e:{r:lastRow,c:lastColumn}};
  }
  // Why a worksheet past the cells is refused, in words a person can act on. Its lines that hold a value may fit while its
  // filled range does not, its empty rows counted as cells: a value typed far below its lines (row 1,048,576 under 5,000)
  // is named with where it stands when the empty rows after the sheet's last line within the cells are what take it past
  // them, and otherwise the empty rows are counted, rather than a small sheet called too large (the Accuracy review,
  // 2026-12-16). `range` is the sheet's filled range.
  function pastCells(sheet,range,most,XLSX){
    const width=range.e.c-range.s.c+1,reach=range.s.r+Math.floor(most/width),rows=[];
    if(sheet['!data'])sheet['!data'].forEach((row,r)=>{if(row&&row.some(holds))rows.push(r);});
    else rows.push(...new Set(Object.keys(sheet).filter(address=>address[0]!=='!'&&holds(sheet[address]))
      .map(address=>XLSX.utils.decode_cell(address).r)));
    rows.sort((a,b)=>a-b);
    const limit='each worksheet may contain at most '+most.toLocaleString('en-US')+' cells';
    if((rows.length-1)*width>most)return limit;
    const within=rows.filter(r=>r<=reach),past=rows.find(r=>r>reach),last=within[within.length-1];
    const row=r=>(r+1).toLocaleString('en-US'),lines=range.e.r-range.s.r;
    const emptyAfter=past===undefined||last===undefined?0:range.e.r-last-rows.filter(r=>r>last).length;
    if(emptyAfter&&(lines-emptyAfter)*width<=most)
      return 'it holds a value at row '+row(past)+', far below its other lines (the last at row '+row(last)+
        '): with the empty rows between, it holds more than '+most.toLocaleString('en-US')+' cells; move or delete what stands below row '+row(last);
    const empty=range.e.r-range.s.r+1-rows.length;
    return limit+', and with its '+empty.toLocaleString('en-US')+' empty row'+(empty===1?'':'s')+' this one holds more';
  }
  // The cell indent an .xlsx file holds. Excel sets a label under another by its cell's alignment indent ("West" over
  // "Mountain" over "Mountain North", no space typed), which no cell's value holds, and the EIA's housing units by
  // region and division came through as one flat list of thirteen areas (fresh dev, 2026-12-04). SheetJS reads each
  // cell format's indent (Styles.CellXf) and not which format a cell has, so the worksheet's own XML is read for the
  // cells whose format indents (bookFiles keeps it). An indent from the right (a right-aligned figure's) sets no
  // label under another. -> worksheet name => ((row, column) => level, both from 0 on the sheet) or null; null
  // where no cell format of the file indents, as in most.
  const MAX_INDENT=250;   // Excel's own
  function cellIndents(workbook,XLSX){
    const formats=workbook.Styles&&workbook.Styles.CellXf,files=workbook.files;
    const part=workbook.Directory&&workbook.Directory.workbooks&&workbook.Directory.workbooks[0];
    if(!formats||!files||!part)return null;
    const levels=formats.map(format=>format&&format.alignment&&format.alignment.horizontal!=='right'
      ?Math.min(MAX_INDENT,Math.max(0,Math.floor(Number(format.alignment.indent)||0))):0);
    if(!levels.some(Boolean))return null;
    // Only the ASCII of a tag's attributes is read, and no byte of a longer UTF-8 character is ASCII.
    const read=path=>{
      const bytes=files[path.replace(/^\//,'')]?.content;
      let out='';
      if(bytes&&bytes.subarray)for(let at=0;at<bytes.length;at+=32768)out+=String.fromCharCode.apply(null,bytes.subarray(at,at+32768));
      return out;
    };
    const folder=part.slice(0,part.lastIndexOf('/')+1);
    const targets=new Map();
    for(const tag of read(folder+'_rels/'+part.slice(folder.length)+'.rels').match(/<(?:\w+:)?Relationship\s[^>]*>/g)||[]){
      const id=/\sId="([^"]*)"/.exec(tag),target=/\sTarget="([^"]*)"/.exec(tag);
      if(id&&target)targets.set(id[1],target[1][0]==='/'?target[1]:folder+target[1]);
    }
    const paths=new Map((workbook.Workbook&&workbook.Workbook.Sheets||[]).map(sheet=>[sheet.name,targets.get(sheet.id)]));
    return name=>{
      const xml=paths.get(name)?read(paths.get(name)):'';
      const cells=new Map();
      const tags=/<(?:\w+:)?c\s[^>]*>/g;
      for(let tag=tags.exec(xml);tag;tag=tags.exec(xml)){
        const format=/\ss="(\d+)"/.exec(tag[0]);
        if(!format||!levels[format[1]])continue;
        const at=/\sr="([A-Z]+)(\d+)"/.exec(tag[0]);
        if(at)cells.set((Number(at[2])-1)*16384+XLSX.utils.decode_col(at[1]),levels[format[1]]);
      }
      return cells.size?(row,column)=>cells.get(row*16384+column)||0:null;
    };
  }
  // The cell indent a live host sends with a grid (the Excel task pane, office/excel/host.js): [row, column, level] of
  // each cell it indents from the left, both from 0 at the grid's first cell, which openGrid writes at the
  // worksheet's first cell. -> ((row, column) => level) or null, as cellIndents gives for a worksheet.
  function gridIndent(grid){
    const cells=new Map();
    for(const cell of Array.isArray(grid.indents)?grid.indents:[]){
      const [r,c,level]=Array.isArray(cell)?cell:[];
      const kept=Math.min(MAX_INDENT,Math.max(0,Math.floor(Number(level)||0)));
      if(Number.isInteger(r)&&Number.isInteger(c)&&r>=0&&c>=0&&c<16384&&kept)cells.set(r*16384+c,kept);
    }
    return cells.size?(row,column)=>cells.get(row*16384+column)||0:null;
  }
  // The whole conversion: file bytes ({buffer}) or live cells ({grids}) -> {ok, sheets, leftOut} or {ok:false,
  // error}, within the upload limits. The upload worker (lib/xlsx-worker.js) runs it off the page; the
  // Google Sheets add-on's sidebar runs it on its page. One tab past the limits refuses the workbook,
  // unless the caller has no picker to choose again from (`leaveOut`, the sidebar): that tab is named in
  // leftOut with the reason, and the others come back. The worksheets past the eighth are left out for every
  // caller and named the same way.
  function convert(data,XLSX,limits){
    const leftOut=[];
    const leaving=(name,reason,named=true)=>{
      if(!data.leaveOut)throw new Error(named?'Sheet "'+name+'": '+reason:reason);
      leftOut.push({name,reason});
    };
    try{
      // A name past what a sheet's may hold, which only a file no spreadsheet program wrote has, is cut (upload-limits.js).
      const opened=worksheets(data,XLSX).map(sheet=>({...sheet,name:[...sheet.name].slice(0,limits.nameChars).join('')}));
      // A question reads limits.sheets worksheets. A workbook that holds more is read by its first ones, in its own
      // order, and the others that hold cells are named as left out, as the Sheets sidebar names the tabs past one
      // read: refused whole, 18 of 95 real government workbooks could not be asked at all through a file upload
      // (2026-11-30).
      let total=0,read=0,cellTotal=0;
      const sheets=[];
      for(const {name,open} of opened){
        // A worksheet's own problem names it: a workbook (or a whole spreadsheet) can have several.
        let normalized,cells=0;
        try{
          const {sheet,date1904,plainText,indent}=open();
          if(read>=limits.sheets){
            if(filledRange(sheet,XLSX))leftOut.push({name,reason:'a question reads '+limits.sheets+' worksheets'});
            continue;
          }
          // A worksheet is read whole and its limits read the range its values fill, a formatted tail left out: a
          // reader stopped at a row count kept the lines above a blank row at the stop, and a total came back short
          // with no notice (60,000 rows with row 50,002 blank read as 50,000; the eighth outside review,
          // 2026-12-16). Refused or read whole, never short. A sheet's cells are its data lines, the filled range's
          // lines under the first, by its columns, as the engine counts a table's (engine/request_validation.py
          // upload_limit_error), the Excel task pane and the Sheets add-on a tab's.
          const range=filledRange(sheet,XLSX);
          if(range&&range.e.c-range.s.c+1>limits.columns)throw new Error('each worksheet may contain at most '+limits.columns.toLocaleString('en-US')+' columns');
          cells=range?(range.e.r-range.s.r)*(range.e.c-range.s.c+1):0;
          if(cells>limits.cells)throw new Error(pastCells(sheet,range,limits.cells,XLSX));
          if(range)sheet['!ref']=XLSX.utils.encode_range(range);
          normalized=range?normalize(sheet,XLSX,{date1904,plainText,titles:limits.titles,besideChars:limits.besideChars,indent}):null;
        }catch(error){leaving(name,(error&&error.message)||String(error));continue;}
        if(!normalized)continue;
        if(cellTotal+cells>limits.cells){
          leaving(name,'the workbook has more than '+limits.cells.toLocaleString('en-US')+' cells',false);continue;
        }
        if(total+normalized.csv.length+(normalized.summaryCsv?normalized.summaryCsv.length:0)>limits.totalChars){
          leaving(name,'the expanded workbook is too large',false);continue;
        }
        cellTotal+=cells;
        total+=normalized.csv.length;
        normalized.import.sourceSheet=name;
        sheets.push({name,...normalized});
        read++;
        if(normalized.summaryCsv){
          total+=normalized.summaryCsv.length;
          const base=name+' summaries';let summaryName=base;
          while(opened.some(other=>other.name===summaryName)||sheets.some(s=>s.name===summaryName))summaryName+=' summary';
          const {indentLevels:_ofTheDataLines,besideNumbers:_ofTheirs,summaryBesideNumbers:besideNumbers,...record}=normalized.import;
          sheets.push({name:summaryName,csv:normalized.summaryCsv,import:{...record,...(besideNumbers?{besideNumbers}:{}),section:'summaries',warnings:[],
            sourceRows:normalized.import.summarySourceRows,summarySourceRows:{encoding:'ranges',count:0,ranges:[]},
            dataRows:normalized.import.summarySourceRows.count}});
        }
      }
      // A summaries table holds only the total rows set aside from its region, so summaries give way
      // before the workbook is refused: five tabs with a total row each were ten tables, over the
      // limit, and the Sheets sidebar has no picker to choose from (2026-10-04).
      const summaries=sheet=>Boolean(sheet.import&&sheet.import.section==='summaries');
      const regions=sheets.filter(sheet=>!summaries(sheet)).length;
      if(regions>limits.sheets)throw new Error('This workbook has more than '+limits.sheets+' data regions. Choose the sheets or regions relevant to your question.');
      let room=limits.sheets-regions,region=null;
      const kept=[];
      for(const sheet of sheets){
        if(!summaries(sheet)){region=sheet;kept.push(sheet);}
        else if(room>0){room--;kept.push(sheet);}
        else region.import.warnings=region.import.warnings.map(warning=>/separated into a summaries table/.test(warning)?
          'Explicit total/subtotal rows were left out to avoid counting them twice; the workbook already fills '+limits.sheets+' tables.':warning);
      }
      return {ok:true,sheets:kept,leftOut};
    }catch(error){
      return {ok:false,error:(error&&error.message)||String(error)};
    }
  }
  root.WORKBOOK_IMPORT={normalize,convert};
})(typeof window==='undefined'?globalThis:window);
