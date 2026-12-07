-- Shared by service cleanup and App preview. Running ownership is determined by OS locks,
-- not persisted statuses: an idle writer can have left running rows behind after a crash.
SELECT conversations.created,
       CASE WHEN json_valid(views.body) THEN views.body ELSE NULL END,
       EXISTS (
           SELECT 1 FROM rounds WHERE rounds.conversation_id = conversations.id
           AND CASE WHEN NOT json_valid(rounds.body) THEN 1
                    ELSE EXISTS (
                        SELECT 1 FROM json_each(rounds.body, '$.seats') AS seat
                        WHERE CASE WHEN seat.type = 'object'
                                   THEN json_extract(seat.value, '$.review') = 'pending'
                                   ELSE 1 END
                    ) END
       )
FROM conversations LEFT JOIN views ON views.conversation_id = conversations.id
WHERE conversations.id = ?1
  AND coalesce(conversations.host, '') != 'bot-room'
