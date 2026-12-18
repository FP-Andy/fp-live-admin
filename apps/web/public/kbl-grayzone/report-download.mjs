function filenamePart(value, fallback) {
  return String(value ?? '').replace(/[\x00-\x1f\x7f<>:"/\\|?*]/g, ' ').replace(/\s+/g, ' ').trim() || fallback;
}

export function reportFilename(match) {
  let number = filenamePart(match.gameNumber, '미확인');
  if (/^\d+$/.test(number)) number = number.padStart(3, '0');
  const home = filenamePart(match.home, '홈팀');
  const away = filenamePart(match.away, '원정팀');
  return `KBL 경기${number} ${home} vs ${away} - 경기 판독 리포트.pdf`;
}

// Poll a small status response. The browser streams the ZIP directly to disk.
export async function prepareDelivery(caseId, api, onProgress, wait = ms => new Promise(resolve => setTimeout(resolve, ms))) {
  const path = `/api/cases/${encodeURIComponent(caseId)}/delivery-package`;
  let result = await api(path + '?prepare=1');
  while (result.ready === false) {
    if (!result.ticket) throw Error('ZIP 검증 정보를 확인할 수 없습니다.');
    onProgress(result.completed, result.total);
    await wait(2000);
    result = await api(path + '?ticket=' + encodeURIComponent(result.ticket));
  }
  if (!result.ready || !result.folder || !result.videoCount) throw Error('전달 자료가 준비되지 않았습니다.');
  return {...result, href: path + '.zip' + (result.ticket ? '?ticket=' + encodeURIComponent(result.ticket) : '')};
}

// Blob downloads also work with local servers started before the filename-header change.
export function bindReportDownload(link, caseId, onError) {
  link.addEventListener('click', async event => {
    if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    try {
      const [matchResponse, pdfResponse] = await Promise.all([
        fetch(`/api/cases/${encodeURIComponent(caseId)}`), fetch(link.href)
      ]);
      if (!matchResponse.ok || !pdfResponse.ok) throw Error('경기 정보 또는 PDF를 불러오지 못했습니다.');
      const match = await matchResponse.json();
      const url = URL.createObjectURL(await pdfResponse.blob());
      const download = document.createElement('a');
      download.href = url;
      download.download = reportFilename(match);
      document.body.append(download);
      download.click();
      download.remove();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
    } catch (error) { onError(error.message); }
  });
}
