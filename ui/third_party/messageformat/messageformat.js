// SPDX-License-Identifier: Apache-2.0
// messageformat 4.1.0 (https://github.com/messageformat/messageformat), Apache License 2.0
// (LICENSE, beside this file). Built into one file with esbuild, then changed: this header,
// and the last line, an ES module's export (README.md, beside this file, says how).
var messageformat = (() => {
  var __defProp = Object.defineProperty;
  var __getOwnPropDesc = Object.getOwnPropertyDescriptor;
  var __getOwnPropNames = Object.getOwnPropertyNames;
  var __hasOwnProp = Object.prototype.hasOwnProperty;
  var __export = (target, all) => {
    for (var name2 in all)
      __defProp(target, name2, { get: all[name2], enumerable: true });
  };
  var __copyProps = (to, from, except, desc) => {
    if (from && typeof from === "object" || typeof from === "function") {
      for (let key of __getOwnPropNames(from))
        if (!__hasOwnProp.call(to, key) && key !== except)
          __defProp(to, key, { get: () => from[key], enumerable: !(desc = __getOwnPropDesc(from, key)) || desc.enumerable });
    }
    return to;
  };
  var __toCommonJS = (mod) => __copyProps(__defProp({}, "__esModule", { value: true }), mod);

  // entry.js
  var entry_exports = {};
  __export(entry_exports, {
    DraftFunctions: () => DraftFunctions,
    MessageFormat: () => MessageFormat,
    parseMessage: () => parseMessage,
    visit: () => visit
  });

  // node_modules/messageformat/lib/cst/names.js
  var bidiChars = /^[\u061c\u200e\u200f\u2066-\u2069]+/;
  var nameChars = /^[-.+0-9A-Z_a-z\u{a1}-\u{61b}\u{61d}-\u{167f}\u{1681}-\u{1fff}\u{200b}-\u{200d}\u{2010}-\u{2027}\u{2030}-\u{205e}\u{2060}-\u{2065}\u{206a}-\u{2fff}\u{3001}-\u{d7ff}\u{e000}-\u{fdcf}\u{fdf0}-\u{fffd}\u{10000}-\u{1fffd}\u{20000}-\u{2fffd}\u{30000}-\u{3fffd}\u{40000}-\u{4fffd}\u{50000}-\u{5fffd}\u{60000}-\u{6fffd}\u{70000}-\u{7fffd}\u{80000}-\u{8fffd}\u{90000}-\u{9fffd}\u{a0000}-\u{afffd}\u{b0000}-\u{bfffd}\u{c0000}-\u{cfffd}\u{d0000}-\u{dfffd}\u{e0000}-\u{efffd}\u{f0000}-\u{ffffd}\u{100000}-\u{10fffd}]+/u;
  var notNameStart = /^[-.0-9]/;
  function parseNameValue(source2, start) {
    let pos2 = start;
    const startBidi = source2.slice(pos2).match(bidiChars);
    if (startBidi)
      pos2 += startBidi[0].length;
    const match = source2.slice(pos2).match(nameChars);
    if (!match)
      return null;
    const name2 = match[0];
    if (notNameStart.test(name2))
      return null;
    pos2 += name2.length;
    const endBidi = source2.slice(pos2).match(bidiChars);
    if (endBidi)
      pos2 += endBidi[0].length;
    return { value: name2.normalize(), end: pos2 };
  }
  var parseUnquotedLiteralValue = (source2, start) => source2.slice(start).match(nameChars)?.[0] ?? "";

  // node_modules/messageformat/lib/data-model/from-cst.js
  var cstKey = /* @__PURE__ */ Symbol.for("CST");

  // node_modules/messageformat/lib/errors.js
  var MessageError = class extends Error {
    type;
    constructor(type, message) {
      super(message);
      this.type = type;
    }
  };
  var MessageSyntaxError = class extends MessageError {
    start;
    end;
    /** @private */
    constructor(type, start, end, expected) {
      let message = expected ? `Missing ${expected}` : type;
      if (start >= 0)
        message += ` at ${start}`;
      super(type, message);
      this.start = start;
      this.end = end ?? start + 1;
    }
  };
  var MessageDataModelError = class extends MessageSyntaxError {
    /** @private */
    constructor(type, node) {
      const { start, end } = node[cstKey] ?? { start: -1, end: -1 };
      super(type, start, end);
    }
  };
  var MessageResolutionError = class extends MessageError {
    source;
    cause;
    constructor(type, message, source2, cause) {
      super(type, message);
      this.source = source2;
      if (cause !== void 0)
        this.cause = cause;
    }
  };
  var MessageFunctionError = class extends MessageError {
    source;
    cause;
    constructor(type, message) {
      super(type, message);
      this.source = "\uFFFD";
    }
  };

  // node_modules/messageformat/lib/data-model/parse.js
  var bidiChars2 = new Set("\u061C\u200E\u200F\u2066\u2067\u2068\u2069");
  var whitespaceChars = new Set("	\n\r \u3000");
  var pos;
  var source;
  var MissingSyntax = (pos2, expected) => new MessageSyntaxError("missing-syntax", pos2, pos2 + expected.length, expected);
  var SyntaxError = (...args) => new MessageSyntaxError(...args);
  function expect(searchString, consume) {
    if (source.startsWith(searchString, pos)) {
      if (consume)
        pos += searchString.length;
    } else {
      throw MissingSyntax(pos, searchString);
    }
  }
  function parseMessage(source_) {
    pos = 0;
    source = source_;
    const decl = declarations();
    if (source.startsWith(".match", pos))
      return selectMessage(decl);
    const quoted = decl.length > 0 || source.startsWith("{{", pos);
    if (!quoted && pos > 0)
      pos = 0;
    const pattern_ = pattern(quoted);
    if (quoted) {
      ws();
      if (pos < source.length) {
        throw SyntaxError("extra-content", pos, source.length);
      }
    }
    return { type: "message", declarations: decl, pattern: pattern_ };
  }
  function selectMessage(declarations2) {
    pos += 6;
    ws(true);
    const selectors = [];
    while (source[pos] === "$") {
      selectors.push(variable());
      ws(true);
    }
    if (selectors.length === 0)
      throw SyntaxError("empty-token", pos);
    const variants = [];
    while (pos < source.length) {
      variants.push(variant());
      ws();
    }
    return { type: "select", declarations: declarations2, selectors, variants };
  }
  function variant() {
    const keys = [];
    while (pos < source.length) {
      ws(keys.length ? "{" : false);
      const next = source[pos];
      if (next === "{")
        break;
      if (next === "*") {
        keys.push({ type: "*" });
        pos += 1;
      } else {
        const key = literal(true);
        key.value = key.value.normalize();
        keys.push(key);
      }
    }
    return { keys, value: pattern(true) };
  }
  function pattern(quoted) {
    if (quoted) {
      if (source.startsWith("{{", pos))
        pos += 2;
      else
        throw MissingSyntax(pos, "{{");
    }
    const pattern2 = [];
    loop: while (pos < source.length) {
      switch (source[pos]) {
        case "{": {
          pattern2.push(expression(true));
          break;
        }
        case "}":
          if (!quoted)
            throw SyntaxError("parse-error", pos);
          break loop;
        default: {
          pattern2.push(text());
        }
      }
    }
    if (quoted) {
      if (source.startsWith("}}", pos))
        pos += 2;
      else
        throw MissingSyntax(pos, "}}");
    }
    return pattern2;
  }
  function declarations() {
    const declarations2 = [];
    ws();
    loop: while (source[pos] === ".") {
      const keyword = source.substr(pos, 6);
      switch (keyword) {
        case ".input":
          declarations2.push(inputDeclaration());
          break;
        case ".local":
          declarations2.push(localDeclaration());
          break;
        case ".match":
          break loop;
        default:
          throw SyntaxError("parse-error", pos);
      }
      ws();
    }
    return declarations2;
  }
  function inputDeclaration() {
    pos += 6;
    ws();
    expect("{", false);
    const valueStart = pos;
    const value2 = expression(false);
    if (value2.type === "expression" && value2.arg?.type === "variable") {
      return { type: "input", name: value2.arg.name, value: value2 };
    }
    throw SyntaxError("bad-input-expression", valueStart, pos);
  }
  function localDeclaration() {
    pos += 6;
    ws(true);
    expect("$", true);
    const name_ = name();
    ws();
    expect("=", true);
    ws();
    expect("{", false);
    const value2 = expression(false);
    return { type: "local", name: name_, value: value2 };
  }
  function expression(allowMarkup) {
    const start = pos;
    pos += 1;
    ws();
    const arg = value(false);
    if (arg)
      ws("}");
    const sigil = source[pos];
    let functionRef;
    let markup;
    switch (sigil) {
      case "@":
      case "}":
        break;
      case ":": {
        pos += 1;
        functionRef = { type: "function", name: identifier() };
        const options_ = options();
        if (options_)
          functionRef.options = options_;
        break;
      }
      case "#":
      case "/": {
        if (arg || !allowMarkup)
          throw SyntaxError("parse-error", pos);
        pos += 1;
        const kind = sigil === "#" ? "open" : "close";
        markup = { type: "markup", kind, name: identifier() };
        const options_ = options();
        if (options_)
          markup.options = options_;
        break;
      }
      default:
        throw SyntaxError("parse-error", pos);
    }
    const attributes_ = attributes();
    if (markup?.kind === "open" && source[pos] === "/") {
      markup.kind = "standalone";
      pos += 1;
    }
    expect("}", true);
    if (functionRef) {
      const exp = arg ? { type: "expression", arg, functionRef } : { type: "expression", functionRef };
      if (attributes_)
        exp.attributes = attributes_;
      return exp;
    }
    if (markup) {
      if (attributes_)
        markup.attributes = attributes_;
      return markup;
    }
    if (!arg)
      throw SyntaxError("empty-token", start, pos);
    return attributes_ ? { type: "expression", arg, attributes: attributes_ } : { type: "expression", arg };
  }
  function options() {
    ws("/}");
    const options2 = {};
    let isEmpty = true;
    while (pos < source.length) {
      const next = source[pos];
      if (next === "@" || next === "/" || next === "}")
        break;
      const start = pos;
      const name_ = identifier();
      if (Object.hasOwn(options2, name_)) {
        throw SyntaxError("duplicate-option-name", start, pos);
      }
      ws();
      expect("=", true);
      ws();
      options2[name_] = value(true);
      isEmpty = false;
      ws("/}");
    }
    return isEmpty ? null : options2;
  }
  function attributes() {
    const attributes2 = {};
    let isEmpty = true;
    while (source[pos] === "@") {
      const start = pos;
      pos += 1;
      const name_ = identifier();
      if (Object.hasOwn(attributes2, name_)) {
        throw SyntaxError("duplicate-attribute", start, pos);
      }
      ws("=/}");
      if (source[pos] === "=") {
        pos += 1;
        ws();
        attributes2[name_] = literal(true);
        ws("/}");
      } else {
        attributes2[name_] = true;
      }
      isEmpty = false;
    }
    return isEmpty ? null : attributes2;
  }
  function text() {
    let value2 = "";
    let i = pos;
    loop: for (; i < source.length; ++i) {
      switch (source[i]) {
        case "\\": {
          const esc = source[i + 1];
          if (!"\\{|}".includes(esc))
            throw SyntaxError("bad-escape", i, i + 2);
          value2 += source.substring(pos, i) + esc;
          i += 1;
          pos = i + 1;
          break;
        }
        case "{":
        case "}":
          break loop;
      }
    }
    value2 += source.substring(pos, i);
    pos = i;
    return value2;
  }
  function value(required) {
    return source[pos] === "$" ? variable() : literal(required);
  }
  function variable() {
    pos += 1;
    return { type: "variable", name: name() };
  }
  function literal(required) {
    if (source[pos] === "|")
      return quotedLiteral();
    const value2 = parseUnquotedLiteralValue(source, pos);
    if (!value2) {
      if (required)
        throw SyntaxError("empty-token", pos);
      else
        return void 0;
    }
    pos += value2.length;
    return { type: "literal", value: value2 };
  }
  function quotedLiteral() {
    pos += 1;
    let value2 = "";
    for (let i = pos; i < source.length; ++i) {
      switch (source[i]) {
        case "\\": {
          const esc = source[i + 1];
          if (!"\\{|}".includes(esc))
            throw SyntaxError("bad-escape", i, i + 2);
          value2 += source.substring(pos, i) + esc;
          i += 1;
          pos = i + 1;
          break;
        }
        case "|":
          value2 += source.substring(pos, i);
          pos = i + 1;
          return { type: "literal", value: value2 };
      }
    }
    throw MissingSyntax(source.length, "|");
  }
  function identifier() {
    const name_ = name();
    if (source[pos] === ":") {
      pos += 1;
      return name_ + ":" + name();
    }
    return name_;
  }
  function name() {
    const name2 = parseNameValue(source, pos);
    if (!name2)
      throw SyntaxError("empty-token", pos);
    pos = name2.end;
    return name2.value;
  }
  function ws(req = false) {
    let next = source[pos];
    let hasWS = false;
    if (req) {
      while (bidiChars2.has(next))
        next = source[++pos];
      while (whitespaceChars.has(next)) {
        next = source[++pos];
        hasWS = true;
      }
    }
    while (bidiChars2.has(next) || whitespaceChars.has(next))
      next = source[++pos];
    if (req && !hasWS && (req === true || !req.includes(source[pos]))) {
      throw MissingSyntax(pos, "' '");
    }
  }

  // node_modules/messageformat/lib/data-model/visit.js
  function visit(msg, visitors) {
    const { node, pattern: pattern2 } = visitors;
    const { functionRef = node, attributes: attributes2 = null, declaration = node, expression: expression2 = node, key = node, markup = node, options: options2 = null, value: value2 = node, variant: variant2 = node } = visitors;
    const handleOptions = (options_, context) => {
      if (options_) {
        const end = options2?.(options_, context);
        if (value2) {
          for (const value_ of Object.values(options_)) {
            value2(value_, context, "option");
          }
        }
        end?.();
      }
    };
    const handleAttributes = (attributes_, context) => {
      if (attributes_) {
        const end = attributes2?.(attributes_, context);
        if (value2) {
          for (const value_ of Object.values(attributes_)) {
            if (value_ !== true)
              value2(value_, context, "attribute");
          }
        }
        end?.();
      }
    };
    const handleElement = (exp, context) => {
      if (typeof exp === "object") {
        let end;
        switch (exp.type) {
          case "expression": {
            end = expression2?.(exp, context);
            if (exp.arg)
              value2?.(exp.arg, context, "arg");
            if (exp.functionRef) {
              const endA = functionRef?.(exp.functionRef, context, exp.arg);
              handleOptions(exp.functionRef.options, context);
              endA?.();
            }
            handleAttributes(exp.attributes, context);
            break;
          }
          case "markup": {
            end = markup?.(exp, context);
            handleOptions(exp.options, context);
            handleAttributes(exp.attributes, context);
            break;
          }
        }
        end?.();
      }
    };
    const handlePattern = (pat) => {
      const end = pattern2?.(pat);
      for (const el of pat)
        handleElement(el, "placeholder");
      end?.();
    };
    for (const decl of msg.declarations) {
      const end = declaration?.(decl);
      if (decl.value)
        handleElement(decl.value, "declaration");
      end?.();
    }
    if (msg.type === "message") {
      handlePattern(msg.pattern);
    } else {
      if (value2)
        for (const sel of msg.selectors)
          value2(sel, "selector", "arg");
      for (const vari of msg.variants) {
        const end = variant2?.(vari);
        if (key)
          vari.keys.forEach(key);
        handlePattern(vari.value);
        end?.();
      }
    }
  }

  // node_modules/messageformat/lib/data-model/validate.js
  function validate(msg, onError = (type, node) => {
    throw new MessageDataModelError(type, node);
  }) {
    let selectorCount = 0;
    let missingFallback = null;
    const annotated = /* @__PURE__ */ new Set();
    const declared = /* @__PURE__ */ new Set();
    const functions = /* @__PURE__ */ new Set();
    const localVars = /* @__PURE__ */ new Set();
    const variables = /* @__PURE__ */ new Set();
    const variants = /* @__PURE__ */ new Set();
    let setArgAsDeclared = true;
    visit(msg, {
      declaration(decl) {
        if (!decl.name)
          return void 0;
        if (decl.value.functionRef || decl.type === "local" && decl.value.arg?.type === "variable" && annotated.has(decl.value.arg.name)) {
          annotated.add(decl.name);
        }
        if (decl.type === "local")
          localVars.add(decl.name);
        setArgAsDeclared = decl.type === "local";
        return () => {
          if (declared.has(decl.name))
            onError("duplicate-declaration", decl);
          else
            declared.add(decl.name);
        };
      },
      expression({ functionRef }) {
        if (functionRef)
          functions.add(functionRef.name);
      },
      value(value2, context, position) {
        if (value2.type !== "variable")
          return;
        variables.add(value2.name);
        switch (context) {
          case "declaration":
            if (position !== "arg" || setArgAsDeclared) {
              declared.add(value2.name);
            }
            break;
          case "selector":
            selectorCount += 1;
            missingFallback = value2;
            if (!annotated.has(value2.name)) {
              onError("missing-selector-annotation", value2);
            }
        }
      },
      variant(variant2) {
        const { keys } = variant2;
        if (keys.length !== selectorCount)
          onError("key-mismatch", variant2);
        const strKeys = JSON.stringify(keys.map((key) => key.type === "literal" ? key.value : 0));
        if (variants.has(strKeys))
          onError("duplicate-variant", variant2);
        else
          variants.add(strKeys);
        missingFallback &&= keys.every((key) => key.type === "*") ? null : variant2;
      }
    });
    if (missingFallback)
      onError("missing-fallback", missingFallback);
    for (const lv of localVars)
      variables.delete(lv);
    return { functions, variables };
  }

  // node_modules/messageformat/lib/dir-utils.js
  var LRI = "\u2066";
  var RLI = "\u2067";
  var FSI = "\u2068";
  var PDI = "\u2069";
  var RTL = "Adlm,Arab,Hebr,Mand,Nkoo,Rohg,Syrc,Thaa";
  function getLocaleDir(locale) {
    if (locale) {
      try {
        if (typeof locale === "string")
          locale = new Intl.Locale(locale);
        const info = locale.getTextInfo?.() ?? locale.textInfo;
        if (info?.direction)
          return info.direction;
        const script = locale.maximize().script;
        if (script)
          return RTL.includes(script) ? "rtl" : "ltr";
      } catch {
      }
    }
    return "auto";
  }

  // node_modules/messageformat/lib/functions/utils.js
  function asBoolean(value2) {
    if (value2 && typeof value2 === "object")
      value2 = value2.valueOf();
    if (typeof value2 === "boolean")
      return value2;
    if (value2 && typeof value2 === "object")
      value2 = String(value2);
    if (value2 === "true")
      return true;
    if (value2 === "false")
      return false;
    throw new RangeError("Not a boolean");
  }
  function asPositiveInteger(value2) {
    if (value2 && typeof value2 === "object")
      value2 = value2.valueOf();
    if (value2 && typeof value2 === "object")
      value2 = String(value2);
    if (typeof value2 === "string" && /^(0|[1-9][0-9]*)$/.test(value2)) {
      value2 = Number(value2);
    }
    if (typeof value2 === "number" && value2 >= 0 && Number.isInteger(value2)) {
      return value2;
    }
    throw new RangeError("Not a positive integer");
  }
  function asString(value2) {
    if (value2 && typeof value2 === "object")
      value2 = value2.valueOf();
    if (typeof value2 === "string")
      return value2;
    if (value2 && typeof value2 === "object")
      return String(value2);
    throw new RangeError("Not a string");
  }

  // node_modules/messageformat/lib/functions/number.js
  function readNumericOperand(value2) {
    let options2 = void 0;
    if (typeof value2 === "object") {
      const valueOf = value2?.valueOf;
      if (typeof valueOf === "function") {
        options2 = value2.options;
        value2 = valueOf.call(value2);
      }
    }
    if (typeof value2 === "string") {
      try {
        value2 = JSON.parse(value2);
      } catch {
      }
    }
    if (typeof value2 !== "bigint" && typeof value2 !== "number") {
      throw new MessageFunctionError("bad-operand", "Input is not numeric");
    }
    return { value: value2, options: options2 };
  }
  function getMessageNumber(ctx, value2, options2, canSelect) {
    let { dir, locales } = ctx;
    if (options2.useGrouping === "never")
      options2.useGrouping = false;
    if (canSelect && "select" in options2 && !ctx.literalOptionKeys.has("select")) {
      ctx.onError("bad-option", "The option select may only be set by a literal value");
      canSelect = false;
    }
    let locale;
    let nf;
    let cat;
    let str;
    return {
      type: "number",
      get dir() {
        if (dir == null) {
          locale ??= Intl.NumberFormat.supportedLocalesOf(locales, options2)[0];
          dir = getLocaleDir(locale);
        }
        return dir;
      },
      get options() {
        return { ...options2 };
      },
      selectKey: canSelect ? (keys) => {
        let numVal = value2;
        if (options2.style === "percent") {
          if (typeof numVal === "bigint")
            numVal *= 100n;
          else
            numVal *= 100;
        }
        const str2 = String(numVal);
        if (keys.has(str2))
          return str2;
        if (options2.select === "exact")
          return null;
        const pluralOpt = options2.select ? { ...options2, select: void 0, type: options2.select } : options2;
        cat ??= new Intl.PluralRules(locales, pluralOpt).select(Number(numVal));
        return keys.has(cat) ? cat : null;
      } : void 0,
      toParts() {
        nf ??= new Intl.NumberFormat(locales, options2);
        const parts = nf.formatToParts(value2);
        locale ??= nf.resolvedOptions().locale;
        dir ??= getLocaleDir(locale);
        return dir === "ltr" || dir === "rtl" ? [{ type: "number", dir, locale, parts }] : [{ type: "number", locale, parts }];
      },
      toString() {
        nf ??= new Intl.NumberFormat(locales, options2);
        str ??= nf.format(value2);
        return str;
      },
      valueOf: () => value2
    };
  }
  function number(ctx, exprOpt, operand) {
    const input = readNumericOperand(operand);
    const value2 = input.value;
    const options2 = Object.assign({}, input.options, {
      localeMatcher: ctx.localeMatcher,
      style: "decimal"
    });
    for (const [name2, optval] of Object.entries(exprOpt)) {
      if (optval === void 0)
        continue;
      try {
        switch (name2) {
          case "minimumIntegerDigits":
          case "minimumFractionDigits":
          case "maximumFractionDigits":
          case "minimumSignificantDigits":
          case "maximumSignificantDigits":
          case "roundingIncrement":
            options2[name2] = asPositiveInteger(optval);
            break;
          case "roundingMode":
          case "roundingPriority":
          case "select":
          // Called 'type' in Intl.PluralRules
          case "signDisplay":
          case "trailingZeroDisplay":
          case "useGrouping":
            options2[name2] = asString(optval);
        }
      } catch {
        ctx.onError("bad-option", `Value ${optval} is not valid for :number option ${name2}`);
      }
    }
    return getMessageNumber(ctx, value2, options2, true);
  }
  function integer(ctx, exprOpt, operand) {
    const input = readNumericOperand(operand);
    const value2 = Number.isFinite(input.value) ? Math.round(input.value) : input.value;
    const options2 = Object.assign({}, input.options, {
      //localeMatcher: ctx.localeMatcher,
      maximumFractionDigits: 0,
      minimumFractionDigits: void 0,
      minimumSignificantDigits: void 0,
      style: "decimal"
    });
    for (const [name2, optval] of Object.entries(exprOpt)) {
      if (optval === void 0)
        continue;
      try {
        switch (name2) {
          case "minimumIntegerDigits":
          case "maximumSignificantDigits":
            options2[name2] = asPositiveInteger(optval);
            break;
          case "select":
          // Called 'type' in Intl.PluralRules
          case "signDisplay":
          case "useGrouping":
            options2[name2] = asString(optval);
        }
      } catch {
        ctx.onError("bad-option", `Value ${optval} is not valid for :integer option ${name2}`);
      }
    }
    return getMessageNumber(ctx, value2, options2, true);
  }

  // node_modules/messageformat/lib/functions/currency.js
  function currency(ctx, exprOpt, operand) {
    const input = readNumericOperand(operand);
    const options2 = Object.assign({}, input.options, {
      localeMatcher: ctx.localeMatcher,
      style: "currency"
    });
    for (const [name2, optval] of Object.entries(exprOpt)) {
      if (optval === void 0)
        continue;
      try {
        switch (name2) {
          case "currency":
          case "currencySign":
          case "roundingMode":
          case "roundingPriority":
          case "trailingZeroDisplay":
          case "useGrouping":
            options2[name2] = asString(optval);
            break;
          case "minimumIntegerDigits":
          case "minimumSignificantDigits":
          case "maximumSignificantDigits":
          case "roundingIncrement":
            options2[name2] = asPositiveInteger(optval);
            break;
          case "currencyDisplay": {
            const strval = asString(optval);
            if (strval === "never") {
              ctx.onError("unsupported-operation", 'Currency display "never" is not yet supported');
            } else {
              options2[name2] = strval;
            }
            break;
          }
          case "fractionDigits": {
            const strval = asString(optval);
            if (strval === "auto") {
              options2.minimumFractionDigits = void 0;
              options2.maximumFractionDigits = void 0;
            } else {
              const numval = asPositiveInteger(strval);
              options2.minimumFractionDigits = numval;
              options2.maximumFractionDigits = numval;
            }
            break;
          }
        }
      } catch {
        ctx.onError("bad-option", `Value ${optval} is not valid for :currency option ${name2}`);
      }
    }
    if (!options2.currency) {
      throw new MessageFunctionError("bad-operand", "A currency code is required for :currency");
    }
    return getMessageNumber(ctx, input.value, options2, false);
  }

  // node_modules/messageformat/lib/functions/datetime.js
  var dateFieldsValues = /* @__PURE__ */ new Set([
    "weekday",
    "day-weekday",
    "month-day",
    "month-day-weekday",
    "year-month-day",
    "year-month-day-weekday"
  ]);
  var dateLengthValues = /* @__PURE__ */ new Set(["long", "medium", "short"]);
  var timePrecisionValues = /* @__PURE__ */ new Set(["hour", "minute", "second"]);
  var timeZoneStyleValues = /* @__PURE__ */ new Set(["long", "short"]);
  var datetime = (ctx, options2, operand) => dateTimeImplementation("datetime", ctx, options2, operand);
  var date = (ctx, options2, operand) => dateTimeImplementation("date", ctx, options2, operand);
  var time = (ctx, options2, operand) => dateTimeImplementation("time", ctx, options2, operand);
  function dateTimeImplementation(functionName, ctx, exprOpt, operand) {
    const options2 = {
      localeMatcher: ctx.localeMatcher
    };
    let value2 = operand;
    if (typeof value2 === "object" && value2 !== null) {
      const opt = value2.options;
      if (opt) {
        options2.calendar = opt.calendar;
        if (functionName !== "date")
          options2.hour12 = opt.hour12;
        options2.timeZone = opt.timeZone;
      }
      if (typeof value2.valueOf === "function")
        value2 = value2.valueOf();
    }
    switch (typeof value2) {
      case "number":
      case "string":
        value2 = new Date(value2);
    }
    if (!(value2 instanceof Date) || isNaN(value2.getTime())) {
      throw new MessageFunctionError("bad-operand", "Input is not a valid date");
    }
    if (exprOpt.calendar !== void 0) {
      try {
        options2.calendar = asString(exprOpt.calendar);
      } catch {
        ctx.onError("bad-option", `Invalid :${functionName} calendar option value`);
      }
    }
    if (exprOpt.hour12 !== void 0 && functionName !== "date") {
      try {
        options2.hour12 = asBoolean(exprOpt.hour12);
      } catch {
        ctx.onError("bad-option", `Invalid :${functionName} hour12 option value`);
      }
    }
    if (exprOpt.timeZone !== void 0) {
      let tz;
      try {
        tz = asString(exprOpt.timeZone);
      } catch {
        ctx.onError("bad-option", `Invalid :${functionName} timeZone option value`);
      }
      if (tz === "input") {
        if (options2.timeZone === void 0) {
          ctx.onError("bad-operand", `Missing input timeZone value for :${functionName}`);
        }
      } else if (tz !== void 0) {
        if (options2.timeZone !== void 0 && tz !== options2.timeZone) {
          throw new MessageFunctionError("bad-option", "Time zone conversion is not supported");
        }
        options2.timeZone = tz;
      }
    }
    if (functionName !== "time") {
      const dfName = functionName === "date" ? "fields" : "dateFields";
      const dlName = functionName === "date" ? "length" : "dateLength";
      const dateFieldsValue = readStringOption(ctx, exprOpt, dfName, dateFieldsValues) ?? "year-month-day";
      const dateLength = readStringOption(ctx, exprOpt, dlName, dateLengthValues);
      const dateFields = new Set(dateFieldsValue.split("-"));
      if (dateFields.has("year"))
        options2.year = "numeric";
      if (dateFields.has("month")) {
        options2.month = dateLength === "long" ? "long" : dateLength === "short" ? "numeric" : "short";
      }
      if (dateFields.has("day"))
        options2.day = "numeric";
      if (dateFields.has("weekday")) {
        options2.weekday = dateLength === "long" ? "long" : "short";
      }
    }
    if (functionName !== "date") {
      const tpName = functionName === "time" ? "precision" : "timePrecision";
      switch (readStringOption(ctx, exprOpt, tpName, timePrecisionValues)) {
        case "hour":
          options2.hour = "numeric";
          break;
        case "second":
          options2.hour = "numeric";
          options2.minute = "numeric";
          options2.second = "numeric";
          break;
        default:
          options2.hour = "numeric";
          options2.minute = "numeric";
      }
      options2.timeZoneName = readStringOption(ctx, exprOpt, "timeZoneStyle", timeZoneStyleValues);
    }
    const dtf = new Intl.DateTimeFormat(ctx.locales, options2);
    let dir = ctx.dir;
    let locale;
    let str;
    return {
      type: "datetime",
      get dir() {
        if (dir == null) {
          locale ??= dtf.resolvedOptions().locale;
          dir = getLocaleDir(locale);
        }
        return dir;
      },
      get options() {
        return { ...options2 };
      },
      toParts() {
        const parts = dtf.formatToParts(value2);
        locale ??= dtf.resolvedOptions().locale;
        dir ??= getLocaleDir(locale);
        return dir === "ltr" || dir === "rtl" ? [{ type: "datetime", dir, locale, parts }] : [{ type: "datetime", locale, parts }];
      },
      toString() {
        str ??= dtf.format(value2);
        return str;
      },
      valueOf: () => value2
    };
  }
  function readStringOption(ctx, options2, name2, allowed) {
    const value2 = options2[name2];
    if (value2 !== void 0) {
      try {
        const str = asString(value2);
        if (allowed && !allowed.has(str))
          throw Error();
        return str;
      } catch {
        ctx.onError("bad-option", `Invalid value for ${name2} option`);
      }
    }
    return void 0;
  }

  // node_modules/messageformat/lib/functions/offset.js
  function offset(ctx, exprOpt, operand) {
    let { value: value2, options: options2 } = readNumericOperand(operand);
    let add;
    try {
      add = "add" in exprOpt ? asPositiveInteger(exprOpt.add) : -1;
    } catch {
      throw new MessageFunctionError("bad-option", `Value ${exprOpt.add} is not valid for :offset option add`);
    }
    let sub;
    try {
      sub = "subtract" in exprOpt ? asPositiveInteger(exprOpt.subtract) : -1;
    } catch {
      throw new MessageFunctionError("bad-option", `Value ${exprOpt.subtract} is not valid for :offset option subtract`);
    }
    if (add < 0 === sub < 0) {
      const msg = 'Exactly one of "add" or "subtract" is required as an :offset option';
      throw new MessageFunctionError("bad-option", msg);
    }
    const delta = add < 0 ? -sub : add;
    if (typeof value2 === "number")
      value2 += delta;
    else
      value2 += BigInt(delta);
    return number(ctx, {}, { valueOf: () => value2, options: options2 });
  }

  // node_modules/messageformat/lib/functions/percent.js
  function percent(ctx, exprOpt, operand) {
    const input = readNumericOperand(operand);
    const options2 = Object.assign({}, input.options, {
      localeMatcher: ctx.localeMatcher,
      style: "percent"
    });
    for (const [name2, optval] of Object.entries(exprOpt)) {
      if (optval === void 0)
        continue;
      try {
        switch (name2) {
          case "roundingMode":
          case "roundingPriority":
          case "signDisplay":
          case "trailingZeroDisplay":
          case "useGrouping":
            options2[name2] = asString(optval);
            break;
          case "minimumFractionDigits":
          case "maximumFractionDigits":
          case "minimumSignificantDigits":
          case "maximumSignificantDigits":
            options2[name2] = asPositiveInteger(optval);
            break;
        }
      } catch {
        ctx.onError("bad-option", `Value ${optval} is not valid for :percent option ${name2}`);
      }
    }
    return getMessageNumber(ctx, input.value, options2, true);
  }

  // node_modules/messageformat/lib/functions/string.js
  function string(ctx, _options, operand) {
    const str = operand === void 0 ? "" : String(operand);
    const selStr = str.normalize();
    return {
      type: "string",
      dir: ctx.dir ?? "auto",
      selectKey: (keys) => keys.has(selStr) ? selStr : null,
      toParts() {
        const { dir } = ctx;
        const locale = ctx.locales[0];
        return dir === "ltr" || dir === "rtl" ? [{ type: "string", dir, locale, value: str }] : [{ type: "string", locale, value: str }];
      },
      toString: () => str,
      valueOf: () => str
    };
  }

  // node_modules/messageformat/lib/functions/unit.js
  function unit(ctx, exprOpt, operand) {
    const input = readNumericOperand(operand);
    const options2 = Object.assign({}, input.options, {
      localeMatcher: ctx.localeMatcher,
      style: "unit"
    });
    for (const [name2, optval] of Object.entries(exprOpt)) {
      if (optval === void 0)
        continue;
      try {
        switch (name2) {
          case "signDisplay":
          case "roundingMode":
          case "roundingPriority":
          case "trailingZeroDisplay":
          case "unit":
          case "unitDisplay":
          case "useGrouping":
            options2[name2] = asString(optval);
            break;
          case "minimumIntegerDigits":
          case "minimumFractionDigits":
          case "maximumFractionDigits":
          case "minimumSignificantDigits":
          case "maximumSignificantDigits":
          case "roundingIncrement":
            options2[name2] = asPositiveInteger(optval);
            break;
        }
      } catch (error) {
        if (error instanceof MessageError) {
          ctx.onError(error);
        } else {
          ctx.onError("bad-option", `Value ${optval} is not valid for :currency option ${name2}`);
        }
      }
    }
    if (!options2.unit) {
      throw new MessageFunctionError("bad-operand", "A unit identifier is required for :unit");
    }
    return getMessageNumber(ctx, input.value, options2, false);
  }

  // node_modules/messageformat/lib/functions/index.js
  var DefaultFunctions = {
    /**
     * Supports formatting as defined in LDML 48.2 for the
     * {@link https://www.unicode.org/reports/tr35/tr35-78/tr35-messageFormat.html#the-currency-function | :currency function}.
     *
     * The `operand` must be a number, BigInt, or string representing a JSON number,
     * or an object wrapping such a value, with a `valueOf()` accessor and an optional `options` object.
     *
     * The `currency` option must be provided by either the operand's `options` or the `exprOpt` expression options.
     */
    currency,
    /**
     * Supports formatting and selection as defined in LDML 48.2 for the
     * {@link https://www.unicode.org/reports/tr35/tr35-78/tr35-messageFormat.html#the-integer-function | :integer function}.
     *
     * The `operand` must be a number, BigInt, or string representing a JSON number,
     * or an object wrapping such a value, with a `valueOf()` accessor and an optional `options` object.
     */
    integer,
    /**
     * Supports formatting and selection as defined in LDML 48.2 for the
     * {@link https://www.unicode.org/reports/tr35/tr35-78/tr35-messageFormat.html#the-number-function | :number function}.
     *
     * The `operand` must be a number, BigInt, or string representing a JSON number,
     * or an object wrapping such a value, with a `valueOf()` accessor and an optional `options` object.
     */
    number,
    /**
     * Supports formatting and selection as defined in LDML 48.2 for the
     * {@link https://www.unicode.org/reports/tr35/tr35-78/tr35-messageFormat.html#the-offset-function | :offset function}.
     *
     * The `operand` must be a number, BigInt, or string representing a JSON number,
     * or an object wrapping such a value, with a `valueOf()` accessor and an optional `options` object.
     */
    offset,
    /**
     * Supports formatting as defined in LDML 48.2 for the
     * {@link https://www.unicode.org/reports/tr35/tr35-78/tr35-messageFormat.html#the-percent-function | :percent function}.
     *
     * The `operand` must be a number, BigInt, or string representing a JSON number,
     * or an object wrapping such a value, with a `valueOf()` accessor and an optional `options` object.
     */
    percent,
    /**
     * Supports formatting and selection as defined in LDML 48.2 for the
     * {@link https://www.unicode.org/reports/tr35/tr35-78/tr35-messageFormat.html#the-string-function | :string function}.
     *
     * The `operand` must be a stringifiable value.
     * An `undefined` value is resolved as an empty string.
     */
    string
  };
  DefaultFunctions = Object.freeze(Object.assign(/* @__PURE__ */ Object.create(null), DefaultFunctions));
  var DraftFunctions = {
    /**
     * Supports formatting as defined in LDML 48.2 for the
     * {@link https://www.unicode.org/reports/tr35/tr35-78/tr35-messageFormat.html#the-date-function | :date function}.
     *
     * The `operand` must be a Date, number, or string representing a date,
     * or an object wrapping such a value, with a `valueOf()` accessor and an optional `options` object.
     */
    date,
    /**
     * Supports formatting as defined in LDML 48.2 for the
     * {@link https://www.unicode.org/reports/tr35/tr35-78/tr35-messageFormat.html#the-datetime-function | :datetime function}.
     *
     * The `operand` must be a Date, number, or string representing a date,
     * or an object wrapping such a value, with a `valueOf()` accessor and an optional `options` object.
     */
    datetime,
    /**
     * Supports formatting as defined in LDML 48.2 for the
     * {@link https://www.unicode.org/reports/tr35/tr35-78/tr35-messageFormat.html#the-time-function | :time function}.
     *
     * The `operand` must be a Date, number, or string representing a date,
     * or an object wrapping such a value, with a `valueOf()` accessor and an optional `options` object.
     */
    time,
    /**
     * Supports formatting as defined in LDML 48.2 for the
     * {@link https://www.unicode.org/reports/tr35/tr35-78/tr35-messageFormat.html#the-unit-function | :unit function}.
     *
     * The `operand` must be a number, BigInt, or string representing a JSON number,
     * or an object wrapping such a value, with a `valueOf()` accessor and an optional `options` object.
     *
     * The `unit` option must be provided by either the operand's `options` or the `exprOpt` expression options.
     */
    unit
  };
  DraftFunctions = Object.freeze(Object.assign(/* @__PURE__ */ Object.create(null), DraftFunctions));

  // node_modules/messageformat/lib/message-value.js
  var BIDI_ISOLATE = /* @__PURE__ */ Symbol("bidi-isolate");

  // node_modules/messageformat/lib/functions/fallback.js
  var fallback = (source2 = "\uFFFD") => ({
    type: "fallback",
    source: source2,
    toParts: () => [{ type: "fallback", source: source2 }],
    toString: () => `{${source2}}`
  });

  // node_modules/messageformat/lib/functions/unknown.js
  var unknown = (source2, input) => ({
    type: "unknown",
    source: source2,
    dir: "auto",
    toParts: () => [{ type: "unknown", value: input }],
    toString: () => String(input),
    valueOf: () => input
  });

  // node_modules/messageformat/lib/resolve/function-context.js
  var MessageFunctionContext = class {
    #ctx;
    #litKeys;
    #source;
    dir;
    id;
    constructor(ctx, source2, options2) {
      this.#ctx = ctx;
      this.#source = source2;
      this.dir = void 0;
      const dirOpt = options2 && Object.hasOwn(options2, "u:dir") ? options2["u:dir"] : void 0;
      if (dirOpt) {
        const dir = String(resolveValue(ctx, dirOpt));
        if (dir === "ltr" || dir === "rtl" || dir === "auto") {
          this.dir = dir;
        } else if (dir !== "inherit") {
          const error = new MessageFunctionError("bad-option", "Unsupported value for u:dir option");
          error.source = getValueSource(dirOpt);
          ctx.onError(error);
        }
      }
      const idOpt = options2 && Object.hasOwn(options2, "u:id") ? options2["u:id"] : void 0;
      this.id = idOpt ? String(resolveValue(ctx, idOpt)) : void 0;
      if (options2) {
        this.#litKeys = /* @__PURE__ */ new Set();
        for (const [key, value2] of Object.entries(options2)) {
          if (value2.type === "literal")
            this.#litKeys.add(key);
        }
      }
    }
    get literalOptionKeys() {
      return new Set(this.#litKeys);
    }
    get localeMatcher() {
      return this.#ctx.localeMatcher;
    }
    get locales() {
      return this.#ctx.locales.map(String);
    }
    onError(error, message) {
      let mfError;
      if (error instanceof MessageFunctionError) {
        mfError = error;
      } else if (typeof error === "string" && typeof message === "string") {
        mfError = new MessageFunctionError(error, message);
      } else {
        mfError = new MessageFunctionError("function-error", String(error));
        mfError.cause = error;
      }
      mfError.source = this.#source;
      this.#ctx.onError(mfError);
    }
  };

  // node_modules/messageformat/lib/resolve/resolve-function-ref.js
  function resolveFunctionRef(ctx, operand, { name: name2, options: options2 }) {
    const fnSource = `:${name2}`;
    const source2 = getValueSource(operand) ?? fnSource;
    try {
      const fnInput = operand ? [resolveValue(ctx, operand)] : [];
      const rf = ctx.functions[name2];
      if (!rf) {
        throw new MessageResolutionError("unknown-function", `Unknown function ${fnSource}`, source2);
      }
      const msgCtx = new MessageFunctionContext(ctx, source2, options2);
      const opt = resolveOptions(ctx, options2);
      const res = rf(msgCtx, opt, ...fnInput);
      if (res === null || typeof res !== "object" || typeof res.type !== "string") {
        throw new MessageResolutionError("bad-function-result", `Function ${fnSource} did not return a MessageValue`, source2);
      }
      const override = { source: source2 };
      if (msgCtx.dir) {
        override.dir = msgCtx.dir;
        override[BIDI_ISOLATE] = true;
      }
      if (msgCtx.id && typeof res.toParts === "function") {
        override.toParts = () => {
          const parts = res.toParts();
          for (const part of parts)
            part.id = msgCtx.id;
          return parts;
        };
      }
      return { ...res, ...override };
    } catch (error) {
      ctx.onError(error instanceof MessageError ? error : new MessageResolutionError("bad-function-result", String(error), source2, error));
      return fallback(source2);
    }
  }
  function resolveOptions(ctx, options2) {
    const opt = /* @__PURE__ */ Object.create(null);
    if (options2) {
      for (const [name2, value2] of Object.entries(options2)) {
        if (!name2.startsWith("u:"))
          opt[name2] = resolveValue(ctx, value2);
      }
    }
    return opt;
  }

  // node_modules/messageformat/lib/resolve/resolve-expression.js
  function resolveExpression(ctx, { arg, functionRef }) {
    if (functionRef) {
      return resolveFunctionRef(ctx, arg, functionRef);
    }
    switch (arg?.type) {
      case "literal": {
        const source2 = `|${arg.value}|`;
        const msgCtx = new MessageFunctionContext(ctx, source2);
        const msgStr = string(msgCtx, {}, arg.value);
        msgStr.source = source2;
        return msgStr;
      }
      case "variable":
        return resolveVariableRef(ctx, arg);
      default:
        throw new Error(`Unsupported expression: ${arg?.type}`);
    }
  }

  // node_modules/messageformat/lib/resolve/resolve-variable.js
  var UnresolvedExpression = class {
    expression;
    scope;
    constructor(expression2, scope) {
      this.expression = expression2;
      this.scope = scope;
    }
  };
  var isScope = (scope) => scope !== null && (typeof scope === "object" || typeof scope === "function");
  function getValue(scope, name2) {
    if (isScope(scope)) {
      if (name2 in scope)
        return scope[name2];
      const parts = name2.split(".");
      for (let i = parts.length - 1; i > 0; --i) {
        const head = parts.slice(0, i).join(".");
        if (head in scope) {
          const tail = parts.slice(i).join(".");
          return getValue(scope[head], tail);
        }
      }
      for (const [key, value2] of Object.entries(scope)) {
        if (key.normalize() === name2)
          return value2;
      }
    }
    return void 0;
  }
  function lookupVariableRef(ctx, { name: name2 }) {
    const value2 = getValue(ctx.scope, name2);
    if (value2 === void 0) {
      const source2 = "$" + name2;
      const msg = `Variable not available: ${source2}`;
      ctx.onError(new MessageResolutionError("unresolved-variable", msg, source2));
    } else if (value2 instanceof UnresolvedExpression) {
      const local = resolveExpression(value2.scope ? { ...ctx, scope: value2.scope } : ctx, value2.expression);
      ctx.scope[name2] = local;
      ctx.localVars.add(local);
      return local;
    }
    return value2;
  }
  function resolveVariableRef(ctx, ref) {
    const source2 = "$" + ref.name;
    const value2 = lookupVariableRef(ctx, ref);
    if (value2 === void 0)
      return fallback(source2);
    let type = typeof value2;
    if (type === "object") {
      const mv2 = value2;
      if (mv2.type === "fallback")
        return fallback(source2);
      if (ctx.localVars.has(mv2)) {
        mv2.source = source2;
        return mv2;
      }
      if (value2 instanceof Number)
        type = "number";
      else if (value2 instanceof String)
        type = "string";
    }
    let msgFn;
    switch (type) {
      case "bigint":
      case "number":
        msgFn = ctx.functions.number;
        break;
      case "string":
        msgFn = ctx.functions.string;
        break;
      default:
        return unknown(source2, value2);
    }
    const msgCtx = new MessageFunctionContext(ctx, source2);
    const mv = msgFn(msgCtx, {}, value2);
    mv.source = source2;
    return mv;
  }

  // node_modules/messageformat/lib/resolve/resolve-value.js
  function resolveValue(ctx, value2) {
    switch (value2.type) {
      case "literal":
        return value2.value;
      case "variable":
        return lookupVariableRef(ctx, value2);
      default:
        throw new Error(`Unsupported value: ${value2.type}`);
    }
  }
  function getValueSource(value2) {
    switch (value2?.type) {
      case "literal":
        return "|" + value2.value.replaceAll("\\", "\\\\").replaceAll("|", "\\|") + "|";
      case "variable":
        return "$" + value2.name;
      default:
        return void 0;
    }
  }

  // node_modules/messageformat/lib/resolve/format-markup.js
  function formatMarkup(ctx, { kind, name: name2, options: options2 }) {
    const part = { type: "markup", kind, name: name2 };
    const entries = options2 ? Object.entries(options2) : null;
    if (entries?.length) {
      part.options = {};
      for (const [name3, value2] of entries) {
        if (name3 === "u:dir") {
          const error = new MessageFunctionError("bad-option", `The option ${name3} is not valid for markup`);
          error.source = getValueSource(value2);
          ctx.onError(error);
        } else {
          let rv = resolveValue(ctx, value2);
          if (typeof rv === "object" && typeof rv?.valueOf === "function") {
            rv = rv.valueOf();
          }
          if (name3 === "u:id")
            part.id = String(rv);
          else
            part.options[name3] = rv;
        }
      }
    }
    return part;
  }

  // node_modules/messageformat/lib/select-pattern.js
  function selectPattern(context, message) {
    if (message.type === "message")
      return message.pattern;
    const ctx = message.selectors.map((sel) => {
      const selector = resolveVariableRef(context, sel);
      let selectKey;
      if (typeof selector.selectKey === "function") {
        selectKey = selector.selectKey.bind(selector);
      } else {
        const msg = "Selector does not support selection";
        context.onError(new MessageResolutionError("bad-selector", msg, selector.source));
        selectKey = () => null;
      }
      return {
        selectKey,
        source: selector.source,
        best: null,
        keys: null
      };
    });
    let candidates = message.variants;
    loop: for (let i = 0; i < ctx.length; ++i) {
      const sc = ctx[i];
      if (!sc.keys) {
        sc.keys = /* @__PURE__ */ new Set();
        for (const { keys } of candidates) {
          const key = keys[i];
          if (!key)
            break loop;
          if (key.type !== "*")
            sc.keys.add(key.value);
        }
      }
      try {
        sc.best = sc.keys.size ? sc.selectKey(sc.keys) : null;
      } catch (error) {
        const msg = "Selection failed";
        context.onError(new MessageResolutionError("bad-selector", msg, sc.source, error));
        sc.selectKey = () => null;
        sc.best = null;
      }
      candidates = candidates.filter((v) => {
        const k = v.keys[i];
        if (k.type === "*")
          return sc.best == null;
        return sc.best === k.value;
      });
      if (candidates.length === 0) {
        if (i === 0)
          break;
        const prev = ctx[i - 1];
        if (prev.best == null)
          prev.keys?.clear();
        else
          prev.keys?.delete(prev.best);
        for (let j = i; j < ctx.length; ++j)
          ctx[j].keys = null;
        candidates = message.variants;
        i = -1;
      }
    }
    const res = candidates[0];
    if (!res) {
      const msg = "No variant was selected!?";
      context.onError(new MessageResolutionError("no-match", msg, ".match"));
      return [];
    }
    return res.value;
  }

  // node_modules/messageformat/lib/messageformat.js
  var MessageFormat = class {
    #bidiIsolation;
    #dir;
    #localeMatcher;
    #locales;
    #message;
    #functions;
    constructor(locales, source2, options2) {
      this.#bidiIsolation = options2?.bidiIsolation !== "none";
      this.#localeMatcher = options2?.localeMatcher ?? "best fit";
      this.#locales = Array.isArray(locales) ? locales.map((lc) => new Intl.Locale(lc)) : locales ? [new Intl.Locale(locales)] : [];
      this.#dir = options2?.dir ?? getLocaleDir(this.#locales[0]);
      this.#message = typeof source2 === "string" ? parseMessage(source2) : source2;
      validate(this.#message);
      this.#functions = options2?.functions ? Object.assign(/* @__PURE__ */ Object.create(null), DefaultFunctions, options2.functions) : DefaultFunctions;
    }
    /**
     * Format a message to a string.
     *
     * ```js
     * import { MessageFormat } from 'messageformat';
     * import { DraftFunctions } from 'messageformat/functions';
     *
     * const msg = 'Hello {$user.name}, today is {$date :date style=long}';
     * const mf = new MessageFormat('en', msg, { functions: DraftFunctions });
     * mf.format({ user: { name: 'Kat' }, date: new Date('2025-03-01') });
     * ```
     *
     * ```js
     * 'Hello Kat, today is March 1, 2025'
     * ```
     *
     * @param msgParams - Values that may be referenced by `$`-prefixed variable references.
     *   To refer to an inner property of an object value,
     *   use `.` as a separator; in case of conflict, the longest starting substring wins.
     * @param onError - Called in case of error.
     *   If not set, errors are by default logged as warnings.
     */
    format(msgParams, onError) {
      const ctx = this.#createContext(msgParams, onError);
      let res = "";
      for (const elem of selectPattern(ctx, this.#message)) {
        if (typeof elem === "string") {
          res += elem;
        } else if (elem.type === "markup") {
          formatMarkup(ctx, elem);
        } else {
          let mv;
          try {
            mv = resolveExpression(ctx, elem);
            if (typeof mv.toString === "function") {
              if (this.#bidiIsolation && (this.#dir !== "ltr" || mv.dir !== "ltr" || mv[BIDI_ISOLATE])) {
                const pre = mv.dir === "ltr" ? LRI : mv.dir === "rtl" ? RLI : FSI;
                res += pre + mv.toString() + PDI;
              } else {
                res += mv.toString();
              }
            } else {
              const error = new MessageFunctionError("not-formattable", "Message part is not formattable");
              error.source = mv.source;
              throw error;
            }
          } catch (error) {
            ctx.onError(error);
            const errStr = `{${mv?.source ?? "\uFFFD"}}`;
            res += this.#bidiIsolation ? FSI + errStr + PDI : errStr;
          }
        }
      }
      return res;
    }
    /**
     * Format a message to a sequence of parts.
     *
     * ```js
     * import { MessageFormat } from 'messageformat';
     * import { DraftFunctions } from 'messageformat/functions';
     *
     * const msg = 'Hello {$user.name}, today is {$date :date style=long}';
     * const mf = new MessageFormat('en', msg, { functions: DraftFunctions });
     * mf.formatToParts({ user: { name: 'Kat' }, date: new Date('2025-03-01') });
     * ```
     *
     * ```js
     * [
     *   { type: 'text', value: 'Hello ' },
     *   { type: 'bidiIsolation', value: '\u2068' },
     *   { type: 'string', locale: 'en', value: 'Kat' },
     *   { type: 'bidiIsolation', value: '\u2069' },
     *   { type: 'text', value: ', today is ' },
     *   {
     *     type: 'datetime',
     *     dir: 'ltr',
     *     locale: 'en',
     *     parts: [
     *       { type: 'month', value: 'March' },
     *       { type: 'literal', value: ' ' },
     *       { type: 'day', value: '1' },
     *       { type: 'literal', value: ', ' },
     *       { type: 'year', value: '2025' }
     *     ]
     *   }
     * ]
     * ```
     *
     * @param msgParams - Values that may be referenced by `$`-prefixed variable references.
     *   To refer to an inner property of an object value,
     *   use `.` as a separator; in case of conflict, the longest starting substring wins.
     * @param onError - Called in case of error.
     *   If not set, errors are by default logged as warnings.
     */
    formatToParts(msgParams, onError) {
      const ctx = this.#createContext(msgParams, onError);
      const parts = [];
      for (const elem of selectPattern(ctx, this.#message)) {
        if (typeof elem === "string") {
          parts.push({ type: "text", value: elem });
        } else if (elem.type === "markup") {
          parts.push(formatMarkup(ctx, elem));
        } else {
          let mv;
          try {
            mv = resolveExpression(ctx, elem);
            if (typeof mv.toParts === "function") {
              const mp = mv.toParts();
              if (this.#bidiIsolation && (this.#dir !== "ltr" || mv.dir !== "ltr" || mv[BIDI_ISOLATE])) {
                const pre = mv.dir === "ltr" ? LRI : mv.dir === "rtl" ? RLI : FSI;
                parts.push({ type: "bidiIsolation", value: pre }, ...mp, {
                  type: "bidiIsolation",
                  value: PDI
                });
              } else {
                parts.push(...mp);
              }
            } else {
              const error = new MessageFunctionError("not-formattable", "Message part is not formattable");
              error.source = mv.source;
              throw error;
            }
          } catch (error) {
            ctx.onError(error);
            const fb = {
              type: "fallback",
              source: mv?.source ?? "\uFFFD"
            };
            if (this.#bidiIsolation) {
              parts.push({ type: "bidiIsolation", value: FSI }, fb, {
                type: "bidiIsolation",
                value: PDI
              });
            } else {
              parts.push(fb);
            }
          }
        }
      }
      return parts;
    }
    #createContext(msgParams, onError = (error) => {
      try {
        process.emitWarning(error);
      } catch {
        console.warn(error);
      }
    }) {
      const scope = { ...msgParams };
      for (const decl of this.#message.declarations) {
        scope[decl.name] = new UnresolvedExpression(decl.value, decl.type === "input" ? msgParams ?? {} : void 0);
      }
      const ctx = {
        onError,
        localeMatcher: this.#localeMatcher,
        locales: this.#locales,
        localVars: /* @__PURE__ */ new WeakSet(),
        functions: this.#functions,
        scope
      };
      return ctx;
    }
  };
  return __toCommonJS(entry_exports);
})();

export default messageformat;
