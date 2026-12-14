---
name: interface-engineering
description: Design and encode only the minimal interfaces, architecture, and executable interface contracts needed in a codebase, without implementing behavior. Use when the user invokes /interface-engineering or asks for interface engineering, which is an API-driven, test-first interface design using language interfaces, schemas, protobufs, or signatures, with unit tests defining the contract. Keep interface contracts separate from later implementation contracts.
---

Interface engineering focuses exclusively on the smallest amount of code and architecture needed to express an intended interface and constrain its behavior. It is inspired by API-driven design and TDD: design the interface from its consumers' needs, encode expectations as unit tests, and stop before implementing the behavior.

The output is a reviewable, executable contract, not a working feature. Tests specify what a future implementation must satisfy; they are not permission to implement it.

## Three kinds of contracts

### Interface contracts

Interface contracts define what consumers may rely on, regardless of how the interface is implemented.

- Encode the structural contract in the appropriate native form: function signatures, language interfaces, traits, protocols, public types, schemas, protobuf service and message definitions, or equivalent repository conventions.
- Keep semantics that types cannot express in durable contract documentation as well as focused assertions. 

These tests define the contract rather than a preferred implementation. Do not assert private state, internal helper calls, storage layouts, or algorithms unless that detail is explicitly part of the intended interface.

### Implementation contracts

Implementation contracts validate properties of a particular implementation that are not required by the interface contracts. 

Examples include using a particular internal cache, limiting calls to a private dependency, choosing a storage strategy, or maintaining an internal invariant. An alternative conforming implementation may legitimately fail these tests.

Implementation contracts supplement interface contracts. They must not weaken, replace, or silently redefine the public contract. Changing a public expectation is an explicit interface-design decision, not a way to make an implementation pass.

### Dependency contracts

Dependency contracts record what a particular implementation relies on from an external system it talks to, such as a database, object store, queue, third-party API, or the filesystem. They belong to the implementation, not the interface: two implementations of the same interface may have entirely different dependencies.

A dependency contract covers three things:

- Assumptions: the specific behaviors of the external system that the implementation is only correct under, such as consistency, ordering, idempotency, limits, or durability guarantees.
- Boundary crossings: which data and credentials leave the process, and to where. Treat every external system as a trust boundary.
- Failure mapping: how the external system's failures, such as timeouts, partial writes, rate limits, or unavailability, translate into what the interface contract promises its consumers.

Record only the slice the implementation relies on. A dependency contract is not a re-description or wrapper of the external system's API.

Verify assumptions with integration tests against the real system or a faithful emulator, not with mocks that assert call sequences. An assumption that cannot be tested is written down as a stated assumption next to the implementation.

Write a dependency contract when the dependency crosses a trust boundary or its failure modes affect the interface contract. A trivial dependency does not need one.

Effects that consumers rely on, such as "durable before return" or "delivered at most once", are interface contracts. Which external system is used and how it is called is an implementation contract. Dependency contracts cover only what is expected of the external system itself.

## Distinguish interfaces from implementations

Establish a clear, consistent codebase pattern that makes interface declarations distinguishable from their implementations through names, locations, and dependency direction. A reader should be able to find the contract without inspecting a provider's internals. Follow an existing clear convention. If none exists, work with the user to establish one

## Only write interfaces for code to be written

When doing interface engineering, you only need to design interfaces for code you will be implementing. If you are relying on an external system or technology, you should NOT write interfaces and contracts for that component, as it is assumed to already have a defined interface and explicit or otherwise documented contracts. What an implementation relies on from that system is captured as a dependency contract instead.
If the actions that need to be done are imperative steps, then you do not need to write interfaces for those actions


## How to do it

When doing interface design, first you should define the interfaces themselves, before defining tests. This will be an iterative proceess with the user to get the interfaces right

Once the interfaces are acceptable, you should create the interface contracts 


# interface engineering code conventions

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
        implementations/ # tests for the implementations (as needed), including dependency contracts
``
