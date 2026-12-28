// Excel number-format classification, for the workbook importer (lib/workbook-import.js) that a file upload, the
// Google Sheets sidebar and the Excel add-in share, so one workbook reads the same through every door.
(function(root){
  'use strict';
  const ELAPSED=/\[(?:h+|m+|s+)\]/;
  // The date and time codes of a format. Quoted text, escaped characters, padding (`_x`, `*x`)
  // and bracket sections are not codes: a colour ([Red]), a currency or locale ([$USD], [$-409])
  // or a condition ([>=100]) would otherwise read as date letters, and `#,##0.00;[Red]-#,##0.00`
  // turned ordinary amounts into dates. Elapsed-time sections ([h], [mm], [ss]) are kept.
  function codes(format){
    return String(format||'').replace(/"[^"]*"|\\.|[_*]./g,'')
      .replace(/\[(?![hms]+\])[^\]]*\]/gi,'').toLowerCase();
  }
  // [h]:mm, [mm]:ss: accumulated time. Excel stores it as a day count like a date, but it is a
  // duration: the importer writes it as the time the sheet shows, never as a timestamp near the 1899 epoch.
  function isElapsed(format){return ELAPSED.test(codes(format));}
  function isDate(format){
    const c=codes(format);
    return !ELAPSED.test(c)&&/[ydhms]/.test(c)&&/[ymd]/.test(c);
  }
  // 0%, 0.00%: Excel stores the fraction (0.2) and shows the percent (20%).
  function isPercent(format){return codes(format).includes('%');}
  root.NUMBER_FORMAT={codes,isElapsed,isDate,isPercent};
})(typeof window==='undefined'?globalThis:window);
