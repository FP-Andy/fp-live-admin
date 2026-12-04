export const FPA_DRAFT_STORAGE_KEY = 'fpa-live-draft-v1';
export const FPA_DRAFT_EVENT = 'fpa-draft-state';

/** 초안 저장 키 — 클립 귀속 모드(클립 검수에서 연 씬모션 편집, ?clipId=)는 클립마다 따로 둔다.
 *
 *  초안은 탭 하나의 sessionStorage 에 산다. 키가 하나뿐이면 클립 2 편집기의 초안이 같은 탭에서 연
 *  클립 3 편집기에 되살아나, 클립 3 의 저장본·이어 온 명단(scene-settings)을 '저장 안 한 작업' 으로 보고
 *  건너뛰었다 — 그 상태로 저장하면 클립 2 내용이 클립 3 에 들어갈 수 있었다(12-04 승준: 바꾼 명단이 다음
 *  클립에 안 보임). 일반(경기) 모드는 지금 키 그대로라 나가기 경고(FpaDraftGuard)도 그대로다. */
export function fpaDraftKey(clipId?: string | null): string {
  const id = (clipId ?? '').trim();
  return id ? `${FPA_DRAFT_STORAGE_KEY}:clip:${id}` : FPA_DRAFT_STORAGE_KEY;
}
