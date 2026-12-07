// GPU 끄기 안내창을 띄울 화면 — **GPU 를 실제로 쓰는 화면만**(2026-12-07 승준: 콘솔 쓰던 사람에게 떠서 불편).
//
// 하이라이트 메뉴 전체(/admin/highlight/…)에 띄우던 것을 좁힌다. FinePlay 클립 태깅·직접 만들기·클립 검수·
// 보관함 같은 화면은 GPU 를 안 쓴다(클립 렌더는 앱 서버 CPU — gpu_auto_stop.py 머리말 "GPU를 쓰지 않는 것").
// 그런 화면에서 30분 태깅 중에 화면을 가리는 '끄기 예고'가 뜨면 일만 끊긴다.
//
// GPU 작업을 넣는 화면: AI 하이라이트(목록 /admin/highlight 자체), 선수 하이라이트(upload·player),
// 중계 오버레이(overlay), 추적(fpa/tracking), 코트사이드, 시스템(GPU 켜고 끄기).
// 'exact' 는 그 주소만, 'prefix' 는 그 아래 화면까지.

export const GPU_NOTICE_PATHS: { path: string; match: 'exact' | 'prefix' }[] = [
  { path: '/admin/highlight', match: 'exact' },
  { path: '/admin/highlight/upload', match: 'prefix' },
  { path: '/admin/highlight/player', match: 'prefix' },
  { path: '/admin/highlight/overlay', match: 'prefix' },
  { path: '/admin/fpa/tracking', match: 'prefix' },
  { path: '/admin/futsal/fpa/tracking', match: 'prefix' },
  { path: '/admin/basketball/courtside', match: 'prefix' },
  { path: '/admin/system', match: 'prefix' },
];

export function isGpuNoticePage(pathname: string, rules = GPU_NOTICE_PATHS): boolean {
  const path = (pathname || '').replace(/\/+$/, '') || '/';
  return rules.some(({ path: rule, match }) => (
    path === rule || (match === 'prefix' && path.startsWith(`${rule}/`))
  ));
}
