-- Preserve every existing card, including boards already above five.
ALTER TABLE projects ADD COLUMN active_task_limit INTEGER NOT NULL DEFAULT 5
    CHECK (active_task_limit > 0);

-- Existing Ready assignments retain their meaning. Only captures made by
-- agents after enabling the priority policy receive this marker.
ALTER TABLE tasks ADD COLUMN agent_capture_pending INTEGER NOT NULL DEFAULT 0
    CHECK (agent_capture_pending IN (0,1));

-- An explicit human placement or assignment makes a captured task ordinary
-- Ready work. Observe the same transactional event for individual and bulk
-- changes, including writes from a retained release.
CREATE TRIGGER confirm_agent_capture AFTER INSERT ON events
WHEN NEW.task_id IS NOT NULL AND (
    NEW.type IN ('task.moved','task.assigned','bug.triaged') OR
    (NEW.type='task.updated' AND (
        json_type(CASE WHEN json_valid(NEW.payload) THEN NEW.payload ELSE '{}' END,'$.assignee') IS NOT NULL OR
        EXISTS(SELECT 1 FROM json_each(CASE WHEN json_valid(NEW.payload) THEN NEW.payload ELSE '{}' END,'$.changed_fields') WHERE value='column_id')
    ))
) AND EXISTS(SELECT 1 FROM actors WHERE id=NEW.actor_id AND kind='human')
BEGIN
    UPDATE tasks SET agent_capture_pending=0 WHERE id=NEW.task_id AND agent_capture_pending=1;
END;
