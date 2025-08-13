# README

Connect to your Postgres.

Select the tables (projects, issues, users, issue_types, priorities, statuses, issue_links, worklogs, comments).

Right-click → ER Diagram → Create New ER Diagram.

## Tables (9)

- projects 
- issues
- users
- issue_types
- priorities
- statuses
- issue_links
- worklogs
- comments


## ENDPOINTS

Project metadata

Purpose	Endpoint	Notes
List all projects	/rest/api/2/project	Returns all projects the authenticated user can see.
Issue types	/rest/api/2/issuetype	Used to populate the issue_types dimension table.
Statuses	/rest/api/2/status	For statuses table, includes status category.
Priorities	/rest/api/2/priority	For priorities table.

Issues (main entity)

Purpose	Endpoint	Notes
Search issues in bulk	/rest/api/2/search	Used with pagination (startAt, maxResults). Filters with optional JQL and updated-since date. Pulls core fields like summary, project, issuetype, priority, status, reporter, assignee, parent, created, updated.

Related entities for each issue

Purpose	Endpoint	Notes
Issue links	/rest/api/2/issue/{issueIdOrKey}?fields=issuelinks	Returns "blocks", "relates to", etc.
Worklogs	/rest/api/2/issue/{issueIdOrKey}/worklog	All logged work for the issue.
Comments	/rest/api/2/issue/{issueIdOrKey}/comment	Paginated; can be large for active issues.

User data

Purpose	How it's retrieved	Notes
Populate users table	Extracted from reporter, assignee, worklog.author, comment.author fields in the above responses.	The account IDs in Server are usually name or key instead of Atlassian account IDs used in Cloud.