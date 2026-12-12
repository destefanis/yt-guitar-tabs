export function reviewSelection(input = {}) {
  return {primary:input.primaryReviewEnabled !== false};
}

export function plannedInput({videoId, startSeconds, mode, endSeconds, trimIdle}, selection) {
  // Explicitly disable second reviews even when a saved draft came from an older form.
  return {videoId, startSeconds, mode, ...(endSeconds !== undefined && {endSeconds}), ...(trimIdle === false && {trimIdle}), primaryReviewEnabled:selection.primary, ...(selection.primary ? {reviewEngine:'astra'} : {}), secondaryReviewMode:'full', secondaryBudgetUsd:0};
}

export function samePlannedRequest(signature, input) {
  try {
    const saved = JSON.parse(signature);
    return saved.videoId === input.videoId && saved.mode === input.mode && saved.startSeconds === input.startSeconds &&
      saved.endSeconds === input.endSeconds && (saved.trimIdle ?? true) === (input.trimIdle ?? true) &&
      reviewSelection(saved).primary === input.primaryReviewEnabled &&
      (!input.primaryReviewEnabled || (saved.reviewEngine || 'gemini') === (input.reviewEngine || 'gemini'));
  } catch { return false; }
}
