"""Idempotent live migration; keep identical to 05_onboarding_llm_trial.sql."""

ONBOARDING_LLM_DDL = """
-- One-time eligibility snapshot: existing users get a trial only if their tour is pending.
-- New accounts are eligible by default; completing/skipping the tour never resets usage.
DO $$
BEGIN
    PERFORM pg_advisory_xact_lock(71940282601);
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'users'
          AND column_name = 'onboarding_llm_eligible'
    ) THEN
        ALTER TABLE public.users
            ADD COLUMN onboarding_llm_eligible BOOLEAN NOT NULL DEFAULT FALSE,
            ADD COLUMN onboarding_llm_requests_used INTEGER NOT NULL DEFAULT 0
                CHECK (onboarding_llm_requests_used >= 0);
        UPDATE public.users u SET onboarding_llm_eligible = TRUE
        WHERE NOT EXISTS (
            SELECT 1 FROM public.user_onboarding o
            WHERE o.user_id = u.id AND o.demo_seen = TRUE
        );
        ALTER TABLE public.users ALTER COLUMN onboarding_llm_eligible SET DEFAULT TRUE;
    END IF;
END $$;
"""
