from django.db import migrations

FORWARD = """
CREATE FUNCTION careplan_llm_log_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% is append-only: % is not allowed', TG_TABLE_NAME, TG_OP;
END $$;
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON careplan_llmgeneration
    FOR EACH ROW EXECUTE FUNCTION careplan_llm_log_append_only();
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON careplan_llmcall
    FOR EACH ROW EXECUTE FUNCTION careplan_llm_log_append_only();
"""
REVERSE = """
DROP TRIGGER append_only ON careplan_llmcall;
DROP TRIGGER append_only ON careplan_llmgeneration;
DROP FUNCTION careplan_llm_log_append_only();
"""


class Migration(migrations.Migration):
    dependencies = [("careplan", "0005_llm_call_log")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
