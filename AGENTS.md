# Guidance

- Dont write ADRs, rely on interface engineering principals and best practices to guide architecutre and design decisions
- Before implementing a new large feature or request, do research on existing popular libraries or open source projects (with permissive licenses for commericalization) that we can use to implement the feature instead of building it from scratch.
- If i ever ask you to do something or suggest something that you think (based on research) is a bad idea, tell me about why it is a bad idea and check if i still want to do it BEFORE doing it. 
- Architecture and technical decisions and choices in this codebase are based on the best available known information at the time of authoring, so during the process of developement, technical requirements or scope may change that requires refactoring of existing code and conflicing with existing decisions. at all times, try to take into account the new direction being presented, understand the overall intent, and make any refactors and updates to that best support a secure, consise, and reliable  software solution. Look to remove unnessecary abstration and complexity if not needed
- When creating files or making refactors and updates to plans, audit and cut out any unnessecary assertions in documentation/comments, and align with best practices and architecture decisions that align with the overall intent of what i am trying to build, and not just the current implementation for that plan
- always build with a secure software architecture in mind. envision possible threat vectors to the code/architecture, and build to mitigate the attack surface. We want to prioritiize flexibility of the application (like emacs), while also attempting to minimize security risks
- i am currently in the development and ideation phase of development, so preserving existing infracture, data, and client contracts is not important. documentation may be out of date and conflict a simpler soltion that better fits an architecture change, and the best practices that come along with the proposed change. a simple, coherent right design for the application i am trying to build is the most important thing to build, and ensure that the codebase reflects this
- always look for the most simple and elegant solution for things, instead of overcomplicating the design. we do not need to envision all future scenarios in our designs, but should design for the future with extensibility in mind. try to make architecture decisions that are 'two way doors'
- before performing an implementation or interface design, use design subagents to evauluate the planned implmentation or interfaces for architectual soundness, clarity, simplicity, and alignment with best practices.
- When performing implementations or planning/reviewing design proposals. prefer to use subagents so that we get a fresh perspective and approach to the problem. When providing context and instructions to the subagent, for verification tasks, ask the subagent not to "validate if something is a good idea" but to determine "what is the best way to achieve the objective", and let the ideal implementation come out of that research
- When building the UX, we want to manage user expectations by ensuring that the flow of information is understandable. This ensures users can understand themselves why resources exist, how they got there, etc. we can expose soome of this information through provenance visualization experiences. these expereinces should not be intrusive or part of the core workflows, but we do need to support the abilitiy for users and agents to userstand how things are connected if they want the knowledge
- We want architecture and value offerings to users to be simple and userful. If we ware designing a feature that from a user facing perspective seems clunky/the UX can be improved, suggest improvements and alternative design approaches. 
- Make it so that all of the functionality of kelpye can be llm-driven
- When building components, build them so that execution provenance is possible, and we can easily do execution profiling to determine expensive operations and bottlenecks to the system
- I want to make the keymap binding and plugin system VERY TRANSPARENT to users, so they know exactly what keybinds exist/configurations for the plugins, and if updates need to be made they are easy to find and update
- Use type hinting and static analysis tools to ensure code quality and maintainability. This will help catch potential issues early in the development process and improve overall code readability. Use the pyrefly type checker to validate type safety during development
- Whenerver possible, make tests async/parallelizable
- When building features for agents that have reasonable security tradeoffs between functionality and security implications, we should default to creating a scope which governs the behavior, and have the default agent scope setting be some middle ground between permissive and secure 
- As we go along and build new features, we have an opporutnity to refine/simplify/clarify existing logic and abstration, performing "opportunistic refinement" on code paths we encounter. Try to evauate the interfaces and abstractions met with code we interact with, and make improvements and refactors to better align with the direction the codebase needs. We dont need to catch everything in each pass, but should aim to improve a few things (if possible) with each pass. DO NOT OVER OPTIMIZE, since we dont need to fix everything we see. Be selective with the optimizations you plan to make, using a 80/20 optimization strategy 
- Narrative and documentation should not be the primary encoding for knowledge and truth of the codebase, but should be used to provide context and clarity for the codebase. The code itself should be the primary source of truth, and should be written in a way that is clear, concise, and self-documenting. 
- Documentation and comments should not be behavior contracts, if there are things we need to constrain, do them via interface engineering principals via interface/implementation/dependency constraint
- Prefer to not use strings to denote types, instead use variables/structs/enums to denote types, and use type hinting to enforce type safety. 
- Agressively delete stale tests and code that are no longer needed
- When building out unit tests for plugins associated with keybinds, dont test things associated with configuration (like the default keybinds a plugin uses for a command), but rather test configurabilitiy. this allows me to make default keybind changes without breaking any existing tests
- After completing a full interface or an implementation pass, automatically do a review of the code you just added before proceeding to the next phase



## Models

- Use opus 5.6 for subagents 


# interface engineering conventions

when building out codebases interfaces (see the interface engineering skill), structure code like this (or whatever version of this makes sense within the target language)


``
src
    interfaces/ # this is where you put all of the interfaces for this level of the codebase
        a   # some interface file in some programming language
        b
        c
    implementations/
        a/  # implementations for interfaces in that lanauage
            implementation_file_1
            implementation_file_2
            implementation_file_3
        b/
            implementation_file_1
            implementation_file_2
            interfaces/     # if we want to build interfaces+implementations for a implementation, we can 
                interface_1/
                interface_2/
            implementations/
                ...
        c/
            ...
tests/
    unit/ # unit tests
        interfaces/ # tdd style tests for the interfaces
        implementations/ # tests for the implementations
    integration/ # integration tests
        interfaces/ # integration tests for the interfaces (as needed)
        implementations/ # tests for the implementations (as needed)
``

