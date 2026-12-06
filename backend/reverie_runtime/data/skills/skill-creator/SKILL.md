---
name: skill-creator
description: "Draft a project skill only when the user explicitly asks to save or refine a repeatable workflow for later use in this project."
mode: pull
---

# Create a project skill

## Decide what to keep
- Start only from the user's request to preserve a repeatable workflow.
- Identify the intended trigger, reusable outcome, and checks that catch common mistakes.
- Separate project-specific decisions from one-off inputs or incidental implementation details.
- If a workflow depends on permissions, name the decision the user owns and what to do if approval is absent.
- If a requested workflow exists as a project package, read it before preparing a replacement.
- Never collect secrets, user data, or private paths into examples or bundled scripts.

## Draft the entry point
- Choose a short lowercase kebab-case slug up to 64 characters.
- Use the same slug for the folder and the frontmatter name.
- Begin with YAML frontmatter with name, description, mode: pull, and status: experimental.
- Use one direct description that states when to load the workflow.
- Explain the non-obvious decision points, ordering constraints, and verification in the body.
- Give failure and recovery branches where the agent would otherwise repeat an error.
- Keep examples generic and enough to clarify the difficult decision.
- Preserve user authorization as a condition for external mutations.

## Package supporting details
- Add a file under references/ only when detail should be loaded on demand.
- Point each reference from the step that needs it.
- Package scripts only when deterministic execution improves reliability.
- Document script input, side effects, success output, and how to check it.
- Keep paths relative to the package. Use the workspace's normal file tools and approval flow.
- Do not overwrite an existing package without checking whether it is the intended target.

## Write and verify the draft
- Write the entry point to `.reverie/skills/<slug>/SKILL.md`.
- Save any references or scripts beside the entry point.
- Read the generated file back and check frontmatter, slug, references, and explicit stop conditions.
- Check the workflow against a plausible representative input.
- Check that an unrelated request would not trigger the description.
- Confirm the draft still says status: experimental.
- For a requested revision to a live package, explain that changed content requires review before it becomes active.

## Hand off for approval
- Give the direct workspace path and a compact description of the workflow.
- Tell the user to open the project skill in Skills, review the file and resources, and select the project activation action.
- Leave the activation decision to the project owner.
- Mention the available options to disable or return the package to draft when the user asks about reversal.

Load `references/draft-format.md` if the package needs a frontmatter example or review checklist.
