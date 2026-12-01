ALTER TABLE user_profiles
    ADD COLUMN IF NOT EXISTS onboarding_completed BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE user_feedback
    ADD COLUMN IF NOT EXISTS study_rated BOOLEAN NOT NULL DEFAULT FALSE;

UPDATE user_profiles
SET onboarding_completed = TRUE
WHERE selected_tags <> '{}' OR signal_goals <> '{}' OR workflow_query <> '';

UPDATE user_feedback
SET study_rated = TRUE
WHERE relevance_score IS NOT NULL OR is_unfamiliar = FALSE;
