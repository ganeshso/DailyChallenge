# Project Overview

## Purpose

Daily Challenge is a learning platform that helps students practise through a short daily question, answer feedback, explanations, and lightweight rewards.

## Initial scope

- Target classes: 3–5
- Subject: Maths
- Initial topics: Division, Fractions, Measurement, Time, and Money
- First delivery channel: Telegram
- Question source: teacher-approved question bank
- Initial publishing: teacher-initiated/manual

## Core experience

1. A teacher prepares and publishes a daily challenge to a student group.
2. Students answer through a Telegram poll.
3. Students receive private feedback and an explanation after answering.
4. A group explanation is published when the configurable participation threshold is reached (default 60%), counting distinct eligible students with a valid current response.
5. A final group explanation is published when the poll closes, even if the threshold was not reached.
6. Correct answers earn points; badges and leaderboards provide motivation.

## Product constraints

- Keep business rules independent of Telegram.
- Start with free/minimal infrastructure.
- Build locally before deployment.
- AI question generation and WhatsApp are later enhancements.
