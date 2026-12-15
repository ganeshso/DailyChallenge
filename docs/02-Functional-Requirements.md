# Functional Requirements

## Challenge delivery

- One question per day per group.
- A challenge has a question, answer options, correct answer, explanation, publish time, and closing time.
- A teacher can manually publish an approved question.
- Students can submit or change their poll response while the poll is open.

## Participation and explanations

- Snapshot the eligible student count when a challenge is published.
- Participation threshold is `ceil(eligible_student_count * 0.5)`.
- Count distinct eligible students with a valid current response.
- Publish the group explanation once the threshold is reached.
- Publish the final group explanation when the poll closes, regardless of threshold.

## Rewards

- Award points for correct answers.
- Maintain an auditable points ledger.
- Support badges and leaderboards in a later implementation phase.

## Initial exclusions

- Automated scheduling
- AI-generated questions without teacher approval
- WhatsApp delivery
- Paid infrastructure and advanced background-processing platforms
