# Functional Requirements

## Challenge delivery

- One question per day per group.
- A challenge has a question, answer options, correct answer, explanation, publish time, and closing time.
- A teacher can manually publish an approved question.
- Students can submit or change their poll response while the poll is open.

## Participation and explanations

- Snapshot the eligible student count when a challenge is published.
- The group explanation participation threshold is configurable and defaults to 60%.
- Count distinct students in the publication-time eligible participant snapshot who have a valid current response. Multiple edits or revotes by one student count once; a retracted or invalid current response does not count.
- Calculate the required participation count as `ceil(snapshot_count * configured_threshold)`; for example, the default is `ceil(snapshot_count * 0.60)`.
- Publish the group explanation once the threshold is reached.
- Publish the final group explanation when the poll closes, regardless of threshold.

Threshold configuration, response evaluation, and explanation processing remain future implementation work. The 60% default is an approved product decision; changing the configuration must not change the existing final-explanation-at-poll-closure behavior.

## Rewards

- Award points for correct answers.
- Maintain an auditable points ledger.
- Support badges and leaderboards in a later implementation phase.

## Initial exclusions

- Automated scheduling
- AI-generated questions without teacher approval
- WhatsApp delivery
- Paid infrastructure and advanced background-processing platforms
